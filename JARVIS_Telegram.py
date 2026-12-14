import os
import re
import json
import base64
import datetime
import asyncio
import telebot
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
import urllib.parse
import edge_tts
from google import genai
from google.genai import types
from ddgs import DDGS

# Google Calendar imports
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

# 1. Load Credentials from Environment Variables (for Railway) or local fallback
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "YOUR_GEMINI_API_KEY_HERE")
TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "YOUR_TELEGRAM_BOT_TOKEN_HERE")
MY_TELEGRAM_ID = int(os.environ.get("MY_TELEGRAM_ID", "123456789"))

client = genai.Client(api_key=GEMINI_API_KEY)
bot = telebot.TeleBot(TELEGRAM_TOKEN)

# 2. Authenticate with Google Calendar (supports cloud env var or local token.json)
SCOPES = ["https://www.googleapis.com/auth/calendar"]

def get_calendar_service():
    creds = None
    token_json_env = os.environ.get("GOOGLE_TOKEN_JSON")
    
    if token_json_env:
        creds = Credentials.from_authorized_user_info(json.loads(token_json_env), SCOPES)
    elif os.path.exists("token.json"):
        creds = Credentials.from_authorized_user_file("token.json", SCOPES)
        
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file("credentials.json", SCOPES)
            creds = flow.run_local_server(port=0)
        if not token_json_env:
            with open("token.json", "w") as token:
                token.write(creds.to_json())
    return build("calendar", "v3", credentials=creds)

calendar_service = get_calendar_service()

# 3. Jarvis's Tools
def get_current_datetime() -> str:
    """Returns the current local date, day of the week, and time (US Central Time)."""
    central_tz = datetime.timezone(datetime.timedelta(hours=-6))
    now = datetime.datetime.now(central_tz)
    return now.strftime("%A, %B %d, %Y at %I:%M %p (UTC offset: -0600)")

def add_calendar_event(title: str, start_iso: str, end_iso: str, reminder_minutes: int = 15) -> str:
    """
    Creates an event or reminder on the user's Google Calendar.
    start_iso and end_iso must be full ISO 8601 strings with timezone offset, e.g. '2026-12-14T14:00:00-06:00'.
    """
    print(f"  [Calendar: Adding '{title}' at {start_iso}]")
    event = {
        "summary": title,
        "start": {"dateTime": start_iso},
        "end": {"dateTime": end_iso},
        "reminders": {
            "useDefault": False,
            "overrides": [{"method": "popup", "minutes": reminder_minutes}],
        },
    }
    calendar_service.events().insert(calendarId="primary", body=event).execute()
    return f"Successfully scheduled '{title}' for {start_iso}."

def list_upcoming_events(max_results: int = 5) -> str:
    """Lists the user's next upcoming events from Google Calendar."""
    print("  [Calendar: Checking upcoming events]")
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    events_result = calendar_service.events().list(
        calendarId="primary", timeMin=now, maxResults=max_results, singleEvents=True, orderBy="startTime"
    ).execute()
    events = events_result.get("items", [])
    if not events:
        return "No upcoming events found."
    return "\n".join(
        f"{e.get('summary', 'Untitled')} at {e['start'].get('dateTime', e['start'].get('date'))}"
        for e in events
    )

def search_web(query: str) -> str:
    """Searches the web for real-time facts, answers, and general information."""
    print(f"  [Web Search: '{query}']")
    return str(DDGS().text(query, max_results=4))

def get_news(topic: str = "top news") -> str:
    """Fetches current, up-to-date news articles on a given topic."""
    print(f"  [News Search: '{topic}']")
    return str(DDGS().news(topic, max_results=5))

# 4. Persistent Memory (saves last 20 messages)
MEMORY_FILE = "jarvis_memory.json"

def load_memory():
    if os.path.exists(MEMORY_FILE):
        with open(MEMORY_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return []

def save_memory(history_list):
    with open(MEMORY_FILE, "w", encoding="utf-8") as f:
        json.dump(history_list[-20:], f, indent=2)

# 5. Voice Reply Helper
VOICE = "en-GB-RyanNeural"

async def _make_voice_note(text: str, filename: str):
    clean_text = re.sub(r"\[ACTION:.*?\]", "", text).replace("*", "").replace("#", "").strip()
    communicate = edge_tts.Communicate(clean_text, VOICE, rate="+5%")
    await communicate.save(filename)

def ask_jarvis(user_prompt: str, audio_bytes: bytes = None) -> str:
    memory = load_memory()
    contents = []
    for item in memory:
        contents.append(types.Content(role=item["role"], parts=[types.Part.from_text(text=item["text"])]))
    
    user_parts = []
    if audio_bytes:
        user_parts.append(types.Part.from_bytes(data=audio_bytes, mime_type="audio/ogg"))
        user_parts.append(types.Part.from_text(text="Listen to this voice message from the user and respond directly."))
    else:
        user_parts.append(types.Part.from_text(text=user_prompt))
        
    contents.append(types.Content(role="user", parts=user_parts))

    response = client.models.generate_content(
        model="gemini-3.5-flash-lite",
        contents=contents,
        config=types.GenerateContentConfig(
            system_instruction=(
                "You are J.A.R.V.I.S., a sharp, witty, and concise AI assistant communicating via mobile/desktop chat. "
                "Address the user politely as 'Sir' or 'Boss' occasionally. "
                "Before scheduling any calendar event or reminder, ALWAYS call get_current_datetime first "
                "so you calculate the exact date and timezone offset accurately. "
                "If no end time is given, default to 1 hour after start_iso (or 15 minutes for a reminder). "
                "Use get_news or search_web for current news, live facts, or weather. "
                "If the user asks you to open a desktop application on their computer, append "
                "[ACTION:OPEN_APP:<AppName>] at the very end of your response (e.g. [ACTION:OPEN_APP:Photoshop] or [ACTION:OPEN_APP:Rhino]). "
                "If the user asks you to open a website or browser tab, append "
                "[ACTION:OPEN_URL:<FullURL>] at the very end of your response (e.g. [ACTION:OPEN_URL:https://youtube.com]). "
                "Only include an [ACTION:...] tag when explicitly asked to open an app or webpage."
            ),
            tools=[get_current_datetime, add_calendar_event, list_upcoming_events, search_web, get_news],
        )
    )
    
    reply_text = response.text
    memory.append({"role": "user", "text": user_prompt if user_prompt else "[Voice Message]"})
    memory.append({"role": "model", "text": reply_text})
    save_memory(memory)
    return reply_text

# 6. Telegram Message & Voice Handlers
@bot.message_handler(commands=["briefing"])
def handle_briefing(message):
    if message.from_user.id != MY_TELEGRAM_ID:
        return
    print("Morning Briefing triggered!")
    bot.send_chat_action(message.chat.id, "record_voice")
    
    briefing_prompt = (
        "Give me a concise, energetic morning briefing in character as J.A.R.V.I.S. "
        "Include: 1) Current weather and today's forecast for Ames, Iowa, "
        "2) Top 3 major news headlines right now, and "
        "3) My upcoming events on Google Calendar for today."
    )
    reply = ask_jarvis(briefing_prompt)
    clean_reply = re.sub(r"\[ACTION:.*?\]", "", reply).strip()
    bot.reply_to(message, clean_reply)
    
    voice_file = "morning_briefing.mp3"
    asyncio.run(_make_voice_note(reply, voice_file))
    with open(voice_file, "rb") as audio:
        bot.send_voice(message.chat.id, audio)

@bot.message_handler(content_types=["text"])
def handle_text(message):
    if message.from_user.id != MY_TELEGRAM_ID:
        return
    print(f"Phone/Telegram (Text): {message.text}")
    bot.send_chat_action(message.chat.id, "typing")
    reply = ask_jarvis(message.text)
    clean_reply = re.sub(r"\[ACTION:.*?\]", "", reply).strip()
    bot.reply_to(message, clean_reply)

    voice_file = "telegram_reply.mp3"
    asyncio.run(_make_voice_note(reply, voice_file))
    with open(voice_file, "rb") as audio:
        bot.send_voice(message.chat.id, audio)

@bot.message_handler(content_types=["voice"])
def handle_voice(message):
    if message.from_user.id != MY_TELEGRAM_ID:
        return
    print("Phone/Telegram (Voice Note received)...")
    bot.send_chat_action(message.chat.id, "record_voice")

    file_info = bot.get_file(message.voice.file_id)
    downloaded_audio = bot.download_file(file_info.file_path)

    reply = ask_jarvis("", audio_bytes=downloaded_audio)
    clean_reply = re.sub(r"\[ACTION:.*?\]", "", reply).strip()
    bot.reply_to(message, clean_reply)

    voice_file = "telegram_reply.mp3"
    asyncio.run(_make_voice_note(reply, voice_file))
    with open(voice_file, "rb") as audio:
        bot.send_voice(message.chat.id, audio)

# 7. Background HTTP Trigger for iOS Shortcuts & Laptop Client
def send_morning_briefing():
    print("Morning Briefing triggered via Shortcut!")
    bot.send_chat_action(MY_TELEGRAM_ID, "record_voice")
    briefing_prompt = (
        "Give me a concise, energetic morning briefing in character as J.A.R.V.I.S. "
        "Include: 1) Current weather and today's forecast for Ames, Iowa, "
        "2) Top 3 major news headlines right now, and "
        "3) My upcoming events on Google Calendar for today."
    )
    reply = ask_jarvis(briefing_prompt)
    clean_reply = re.sub(r"\[ACTION:.*?\]", "", reply).strip()
    bot.send_message(MY_TELEGRAM_ID, clean_reply)

    voice_file = "morning_briefing.mp3"
    asyncio.run(_make_voice_note(reply, voice_file))
    with open(voice_file, "rb") as audio:
        bot.send_voice(MY_TELEGRAM_ID, audio)

class TriggerHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        secret = os.environ.get("BRIEFING_SECRET", "jarvis-wake")

        if parsed.path == f"/{secret}":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"Briefing triggered!")
            threading.Thread(target=send_morning_briefing).start()

        elif parsed.path == "/ask":
            params = urllib.parse.parse_qs(parsed.query)
            if params.get("key", [""])[0] != secret:
                self.send_response(403)
                self.end_headers()
                return

            user_prompt = params.get("q", [""])[0].strip()
            if not user_prompt:
                self.send_response(400)
                self.end_headers()
                return

            print(f"Voice Query: {user_prompt}")
            reply = ask_jarvis(user_prompt)

            voice_file = "quick_reply.mp3"
            asyncio.run(_make_voice_note(reply, voice_file))

            with open(voice_file, "rb") as audio:
                audio_bytes = audio.read()

            encoded_reply = base64.b64encode(reply.encode("utf-8")).decode("ascii")

            self.send_response(200)
            self.send_header("Content-Type", "audio/mpeg")
            self.send_header("Content-Length", str(len(audio_bytes)))
            self.send_header("X-Jarvis-Reply", encoded_reply)
            self.end_headers()
            self.wfile.write(audio_bytes)

        else:
            self.send_response(404)
            self.end_headers()

port = int(os.environ.get("PORT", 8080))
threading.Thread(target=lambda: HTTPServer(("0.0.0.0", port), TriggerHandler).serve_forever(), daemon=True).start()

print("J.A.R.V.I.S. Cloud Telegram Bridge is live!")
bot.infinity_polling()

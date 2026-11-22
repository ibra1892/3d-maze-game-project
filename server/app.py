import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import smtplib
import threading
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from functools import wraps

import jwt
import requests
from dotenv import load_dotenv
from flask import Flask, g, jsonify, render_template, request
from google import genai
from google.genai import types
from postgrest.exceptions import APIError
from pydantic import BaseModel
from supabase import create_client
from werkzeug.security import check_password_hash, generate_password_hash

load_dotenv()

SUPABASE_URL = os.environ["SUPABASE_URL"]
SUPABASE_SERVICE_KEY = os.environ["SUPABASE_SERVICE_KEY"]  # server only, never put in Unity
CLERK_PUBLISHABLE_KEY = os.environ["CLERK_PUBLISHABLE_KEY"]
CLERK_SECRET_KEY = os.environ["CLERK_SECRET_KEY"]
STUDENT_TOKEN_SECRET = os.environ["STUDENT_TOKEN_SECRET"]  # signs student login tokens
GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.8-flash")

# The Clerk "frontend API" domain is encoded inside the publishable key.
CLERK_FRONTEND_API = (
    base64.b64decode(CLERK_PUBLISHABLE_KEY.split("_", 2)[2] + "==").decode().rstrip("$")
)
jwks_client = jwt.PyJWKClient(f"https://{CLERK_FRONTEND_API}/.well-known/jwks.json")

db = create_client(SUPABASE_URL, SUPABASE_SERVICE_KEY)
gemini_client = genai.Client(api_key=GEMINI_API_KEY)
app = Flask(__name__)

# No 0/O, 1/I/L so codes are easy to read out loud in a classroom.
ROOM_CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
ROOM_CODE_LENGTH = 6
DIFFICULTIES = {"easy", "medium", "hard"}
MIN_QUESTIONS = 1
MAX_QUESTIONS = 20

# A room is only playable between starts_at and ends_at (chosen by the teacher).
MAX_OPEN_WINDOW_DAYS = 90
# A game that starts just before the room closes may finish after it, so scores are still
# accepted for the game duration plus this many minutes after ends_at.
SCORE_GRACE_MINUTES = 5

EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
STUDENT_TOKEN_DAYS = 30
# Used so a login for an unknown email takes as long as one for a known email.
DUMMY_PASSWORD_HASH = generate_password_hash("not-a-real-password")

# Password reset codes
RESET_CODE_MINUTES = 15       # how long a code works
RESET_MAX_ATTEMPTS = 5        # wrong guesses before the code is thrown away
RESET_COOLDOWN_SECONDS = 60   # minimum time between two code requests for the same account

# Email settings are optional. Without them the reset code is printed in this terminal instead
# of being emailed, which is handy for testing.
SMTP_HOST = os.environ.get("SMTP_HOST", "")
SMTP_PORT = int(os.environ.get("SMTP_PORT", "587"))
SMTP_USER = os.environ.get("SMTP_USER", "")
SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "")
SMTP_FROM = os.environ.get("SMTP_FROM", "") or SMTP_USER


# ---------------------------------------------------------------- helpers

def error(message, status=400):
    return jsonify({"error": message}), status


def generate_room_code():
    return "".join(secrets.choice(ROOM_CODE_ALPHABET) for _ in range(ROOM_CODE_LENGTH))


def to_int(value, minimum, maximum, default=None):
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return number if minimum <= number <= maximum else default


def to_score(value):
    """A final score from the game: a number from 0 to 100, kept to one decimal place."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or not 0 <= number <= 100:  # number != number catches NaN
        return None
    return round(number, 1)


_known_teachers = set()


def fetch_clerk_email(clerk_id):
    try:
        response = requests.get(
            f"https://api.clerk.com/v1/users/{clerk_id}",
            headers={"Authorization": f"Bearer {CLERK_SECRET_KEY}"},
            timeout=10,
        )
        response.raise_for_status()
        user = response.json()
        primary_id = user.get("primary_email_address_id")
        for item in user.get("email_addresses", []):
            if item["id"] == primary_id:
                return item["email_address"]
    except requests.RequestException:
        pass
    return f"{clerk_id}@unknown.invalid"


def ensure_teacher(clerk_id):
    """Create or update the users row the first time a teacher uses the API."""
    if clerk_id in _known_teachers:
        return
    db.table("users").upsert(
        {"clerk_id": clerk_id, "email": fetch_clerk_email(clerk_id), "role": "teacher"},
        on_conflict="clerk_id",
    ).execute()
    _known_teachers.add(clerk_id)


def require_teacher(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        header = request.headers.get("Authorization", "")
        if not header.startswith("Bearer "):
            return error("Oturum bulunamadı.", 401)
        token = header[len("Bearer "):]
        try:
            signing_key = jwks_client.get_signing_key_from_jwt(token)
            claims = jwt.decode(
                token,
                signing_key.key,
                algorithms=["RS256"],
                options={"verify_aud": False},
                leeway=10,
            )
        except jwt.PyJWTError:
            return error("Oturumun süresi dolmuş, tekrar giriş yapın.", 401)
        g.clerk_id = claims["sub"]
        ensure_teacher(g.clerk_id)
        return view(*args, **kwargs)

    return wrapper


def make_student_token(student_id):
    now = datetime.now(timezone.utc)
    claims = {
        "sub": str(student_id),
        "typ": "student",
        "iat": now,
        "exp": now + timedelta(days=STUDENT_TOKEN_DAYS),
    }
    return jwt.encode(claims, STUDENT_TOKEN_SECRET, algorithm="HS256")


def public_student(row):
    return {
        "first_name": row["first_name"],
        "last_name": row["last_name"],
        "email": row["email"],
    }


def require_student(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        header = request.headers.get("Authorization", "")
        if not header.startswith("Bearer "):
            return error("Oturum bulunamadı.", 401)
        try:
            claims = jwt.decode(
                header[len("Bearer "):], STUDENT_TOKEN_SECRET, algorithms=["HS256"], leeway=10
            )
            if claims.get("typ") != "student":
                raise jwt.InvalidTokenError("wrong token type")
            student_id = int(claims["sub"])
        except (jwt.PyJWTError, ValueError, KeyError):
            return error("Oturumun süresi dolmuş, tekrar giriş yapın.", 401)
        result = db.table("students").select("*").eq("id", student_id).limit(1).execute()
        if not result.data:
            return error("Hesap bulunamadı.", 401)
        g.student = result.data[0]
        return view(*args, **kwargs)

    return wrapper


def parse_client_time(value):
    """An ISO 8601 time sent by the teacher page (must include a time zone) -> UTC datetime."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        moment = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        return None
    return moment.astimezone(timezone.utc)


def parse_db_time(value):
    return datetime.fromisoformat(value) if value else None


def room_state(room, now=None):
    """'open', 'not_started' or 'ended'. Rooms without a window (older rooms) are always open."""
    now = now or datetime.now(timezone.utc)
    starts_at = parse_db_time(room.get("starts_at"))
    ends_at = parse_db_time(room.get("ends_at"))
    if starts_at and now < starts_at:
        return "not_started"
    if ends_at and now >= ends_at:
        return "ended"
    return "open"


ROOM_STATE_MESSAGES = {
    "not_started": "Bu oda henüz açılmadı.",
    "ended": "Bu odanın süresi doldu.",
}


def parse_open_window(data, duration_minutes):
    """Reads starts_at / ends_at from a request. Raises ValueError with a message for the teacher."""
    starts_at = parse_client_time(data.get("starts_at"))
    ends_at = parse_client_time(data.get("ends_at"))
    if not starts_at or not ends_at:
        raise ValueError("Açılış ve kapanış zamanını seçiniz.")
    if ends_at <= starts_at:
        raise ValueError("Kapanış zamanı açılış zamanından sonra olmalı.")
    if ends_at <= datetime.now(timezone.utc):
        raise ValueError("Kapanış zamanı geçmişte olamaz.")
    if ends_at - starts_at < timedelta(minutes=duration_minutes):
        raise ValueError(f"Oda en az oyun süresi kadar ({duration_minutes} dakika) açık kalmalı.")
    if ends_at - starts_at > timedelta(days=MAX_OPEN_WINDOW_DAYS):
        raise ValueError(f"Oda en fazla {MAX_OPEN_WINDOW_DAYS} gün açık kalabilir.")
    return starts_at, ends_at


def public_room(room, added_question_count=None):
    data = {
        "room_code": room["room_code"],
        "duration_minutes": room["duration_minutes"],
        "question_count": room["question_count"],
        "starts_at": room.get("starts_at"),
        "ends_at": room.get("ends_at"),
        "status": room_state(room),
        "created_at": room.get("created_at"),
    }
    if added_question_count is not None:
        data["added_question_count"] = added_question_count
    return data


def get_owned_room(room_code):
    result = (
        db.table("rooms")
        .select("*")
        .eq("room_code", room_code.upper())
        .eq("teacher_id", g.clerk_id)
        .limit(1)
        .execute()
    )
    return result.data[0] if result.data else None


def get_room(room_code):
    result = db.table("rooms").select("*").eq("room_code", room_code.upper()).limit(1).execute()
    return result.data[0] if result.data else None


def parse_question(data):
    question_text = (data.get("question_text") or "").strip()
    correct_answer = (data.get("correct_answer") or "").strip()
    hint = (data.get("hint") or "").strip() or None
    difficulty = data.get("difficulty") or "medium"
    # The teacher page asks for several accepted answers separated by commas.
    # They are stored separated by "|" (the format the answer check reads).
    answers = [part.strip() for part in re.split(r"[,|]", correct_answer) if part.strip()]
    if not question_text or not answers:
        raise ValueError("Soru metni ve doğru cevap zorunludur.")
    if difficulty not in DIFFICULTIES:
        raise ValueError("Zorluk kolay, orta veya zor olmalı.")
    return {
        "question_text": question_text,
        "correct_answer": "|".join(answers),
        "hint": hint,
        "difficulty": difficulty,
    }


# ---------------------------------------------------------------- teacher page

@app.get("/")
def teacher_page():
    return render_template(
        "teacher.html",
        clerk_publishable_key=CLERK_PUBLISHABLE_KEY,
        clerk_frontend_api=CLERK_FRONTEND_API,
    )


@app.get("/kayit")
def student_register_page():
    """Opened from the game's "Kayıt Ol" button."""
    return render_template("register.html")


@app.get("/sifre-sifirla")
def password_reset_page():
    """Opened from the game's "Şifremi Unuttum" button."""
    return render_template("reset.html")


# ---------------------------------------------------------------- teacher API

@app.get("/api/rooms")
@require_teacher
def list_rooms():
    rooms = (
        db.table("rooms")
        .select("*")
        .eq("teacher_id", g.clerk_id)
        .order("created_at", desc=True)
        .execute()
        .data
    )
    added = {}
    if rooms:
        codes = [room["room_code"] for room in rooms]
        for row in db.table("questions").select("room_code").in_("room_code", codes).execute().data:
            added[row["room_code"]] = added.get(row["room_code"], 0) + 1
    return jsonify({"rooms": [public_room(room, added.get(room["room_code"], 0)) for room in rooms]})


@app.post("/api/rooms")
@require_teacher
def create_room():
    data = request.get_json(silent=True) or {}
    question_count = to_int(data.get("question_count"), MIN_QUESTIONS, MAX_QUESTIONS)
    if question_count is None:
        return error(f"Soru sayısı {MIN_QUESTIONS} ile {MAX_QUESTIONS} arasında olmalı.")
    duration = to_int(data.get("duration_minutes"), 1, 180)
    if duration is None:
        return error("Oyun süresi 1 ile 180 dakika arasında olmalı.")
    try:
        starts_at, ends_at = parse_open_window(data, duration)
    except ValueError as exc:
        return error(str(exc))

    for _ in range(10):  # retry if a random code collides with an existing one
        room_code = generate_room_code()
        try:
            result = (
                db.table("rooms")
                .insert(
                    {
                        "room_code": room_code,
                        "teacher_id": g.clerk_id,
                        "duration_minutes": duration,
                        "question_count": question_count,
                        "starts_at": starts_at.isoformat(),
                        "ends_at": ends_at.isoformat(),
                    }
                )
                .execute()
            )
            return jsonify({"room": public_room(result.data[0], 0)}), 201
        except APIError as exc:
            if getattr(exc, "code", None) != "23505":  # 23505 = unique violation
                raise
    return error("Oda kodu oluşturulamadı, tekrar deneyin.", 500)


@app.patch("/api/rooms/<room_code>")
@require_teacher
def update_room_window(room_code):
    """Change when the room is open, or close it right now."""
    room = get_owned_room(room_code)
    if not room:
        return error("Oda bulunamadı.", 404)
    data = request.get_json(silent=True) or {}

    if data.get("close_now"):
        now = datetime.now(timezone.utc)
        starts_at = parse_db_time(room.get("starts_at"))
        changes = {"ends_at": now.isoformat()}
        if not starts_at or starts_at >= now:  # the window must stay valid (ends after it starts)
            changes["starts_at"] = (now - timedelta(seconds=1)).isoformat()
    else:
        try:
            starts_at, ends_at = parse_open_window(data, room["duration_minutes"])
        except ValueError as exc:
            return error(str(exc))
        changes = {"starts_at": starts_at.isoformat(), "ends_at": ends_at.isoformat()}

    result = db.table("rooms").update(changes).eq("room_code", room["room_code"]).execute()
    return jsonify({"room": public_room(result.data[0])})


@app.get("/api/teacher/rooms/<room_code>")
@require_teacher
def teacher_room_detail(room_code):
    """The room with its questions and correct answers (the public endpoint hides the answers)."""
    room = get_owned_room(room_code)
    if not room:
        return error("Oda bulunamadı.", 404)
    questions = (
        db.table("questions")
        .select("id, question_text, correct_answer, hint, difficulty")
        .eq("room_code", room["room_code"])
        .order("id")
        .execute()
        .data
    )
    return jsonify({"room": public_room(room, len(questions)), "questions": questions})


@app.delete("/api/rooms/<room_code>")
@require_teacher
def delete_room(room_code):
    room = get_owned_room(room_code)
    if not room:
        return error("Oda bulunamadı.", 404)
    code = room["room_code"]
    # scores and questions reference the room, so they must be deleted first
    db.table("scores").delete().eq("room_code", code).execute()
    db.table("questions").delete().eq("room_code", code).execute()
    db.table("rooms").delete().eq("room_code", code).execute()
    return jsonify({"deleted": code})


@app.post("/api/rooms/<room_code>/questions")
@require_teacher
def add_question(room_code):
    room = get_owned_room(room_code)
    if not room:
        return error("Oda bulunamadı.", 404)
    try:
        question = parse_question(request.get_json(silent=True) or {})
    except ValueError as exc:
        return error(str(exc))
    existing = (
        db.table("questions")
        .select("id", count="exact")
        .eq("room_code", room["room_code"])
        .execute()
        .count
    )
    if existing >= room["question_count"]:
        return error(f"Bu oda dolu. {room['question_count']} soru için kuruldu.")
    question["room_code"] = room["room_code"]
    result = db.table("questions").insert(question).execute()
    return jsonify({"question": result.data[0]}), 201


@app.delete("/api/rooms/<room_code>/questions/<int:question_id>")
@require_teacher
def delete_question(room_code, question_id):
    room = get_owned_room(room_code)
    if not room:
        return error("Oda bulunamadı.", 404)
    db.table("questions").delete().eq("id", question_id).eq("room_code", room["room_code"]).execute()
    return jsonify({"deleted": question_id})


@app.get("/api/rooms/<room_code>/scores")
@require_teacher
def list_scores(room_code):
    room = get_owned_room(room_code)
    if not room:
        return error("Oda bulunamadı.", 404)
    result = (
        db.table("scores")
        .select(
            "player_name, score, failed_attempts, hints_used, duration_seconds, "
            "solved_question_count, total_question_count, won, completed_at"
        )
        .eq("room_code", room["room_code"])
        .order("completed_at", desc=True)
        .execute()
    )
    return jsonify({"scores": result.data})


# ---------------------------------------------------------------- student accounts (Unity)

@app.post("/api/students/register")
def register_student():
    data = request.get_json(silent=True) or {}
    first_name = (data.get("first_name") or "").strip()[:40]
    last_name = (data.get("last_name") or "").strip()[:40]
    email = (data.get("email") or "").strip().lower()
    password = data.get("password") or ""

    if not first_name or not last_name:
        return error("Ad ve soyad zorunludur.")
    if len(email) > 254 or not EMAIL_PATTERN.match(email):
        return error("Geçerli bir e-posta adresi giriniz.")
    if not 8 <= len(password) <= 128:
        return error("Şifre 8 ile 128 karakter arasında olmalı.")
    if data.get("password_confirm") is not None and data["password_confirm"] != password:
        return error("Şifreler birbiriyle eşleşmiyor.")

    try:
        result = (
            db.table("students")
            .insert(
                {
                    "first_name": first_name,
                    "last_name": last_name,
                    "email": email,
                    "password_hash": generate_password_hash(password),
                }
            )
            .execute()
        )
    except APIError as exc:
        if getattr(exc, "code", None) == "23505":  # unique violation: email already used
            return error("Bu e-posta ile açılmış bir hesap zaten var.", 409)
        raise

    student = result.data[0]
    return jsonify({"token": make_student_token(student["id"]), "student": public_student(student)}), 201


@app.post("/api/students/login")
def login_student():
    data = request.get_json(silent=True) or {}
    email = (data.get("email") or "").strip().lower()
    password = data.get("password") or ""

    result = db.table("students").select("*").eq("email", email).limit(1).execute()
    student = result.data[0] if result.data else None

    # Same work for unknown emails, and the same message, so emails cannot be guessed.
    password_ok = check_password_hash(student["password_hash"] if student else DUMMY_PASSWORD_HASH, password)
    if not student or not password_ok:
        return error("E-posta veya şifre hatalı.", 401)

    return jsonify({"token": make_student_token(student["id"]), "student": public_student(student)})


@app.get("/api/students/me")
@require_student
def student_profile():
    """Unity calls this on start-up to check that the saved login is still valid."""
    return jsonify({"student": public_student(g.student)})


# ---------------------------------------------------------------- password reset

def hash_reset_code(student_id, code):
    """Codes are stored only as a keyed hash, so a leaked database does not reveal them."""
    message = f"{student_id}:{code}".encode()
    return hmac.new(STUDENT_TOKEN_SECRET.encode(), message, hashlib.sha256).hexdigest()


def deliver_reset_code(email, code):
    body = (
        f"Maze Game şifre sıfırlama kodun: {code}\n\n"
        f"Kod {RESET_CODE_MINUTES} dakika geçerlidir. "
        "Bu isteği sen yapmadıysan bu e-postayı yok sayabilirsin."
    )

    if not SMTP_HOST or not SMTP_USER or not SMTP_PASSWORD:
        print(f"[EMAIL NOT CONFIGURED] Reset code for {email}: {code}")
        return

    try:
        message = EmailMessage()
        message["Subject"] = "Maze Game şifre sıfırlama kodun"
        message["From"] = SMTP_FROM
        message["To"] = email
        message.set_content(body)

        with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=15) as server:
            server.starttls()
            server.login(SMTP_USER, SMTP_PASSWORD)
            server.send_message(message)
    except Exception as exc:  # the student is told nothing, so the error is only shown here
        print(f"[EMAIL ERROR] Could not send the reset code to {email}: {exc}")


@app.post("/api/students/forgot-password")
def forgot_password():
    data = request.get_json(silent=True) or {}
    email = (data.get("email") or "").strip().lower()
    if len(email) > 254 or not EMAIL_PATTERN.match(email):
        return error("Geçerli bir e-posta adresi giriniz.")

    result = db.table("students").select("id, reset_requested_at").eq("email", email).limit(1).execute()
    if result.data:
        student = result.data[0]
        now = datetime.now(timezone.utc)

        last_request = student.get("reset_requested_at")
        asked_recently = bool(last_request) and (
            now - datetime.fromisoformat(last_request)
        ).total_seconds() < RESET_COOLDOWN_SECONDS

        if not asked_recently:
            code = f"{secrets.randbelow(10 ** 6):06d}"
            db.table("students").update(
                {
                    "reset_code_hash": hash_reset_code(student["id"], code),
                    "reset_expires_at": (now + timedelta(minutes=RESET_CODE_MINUTES)).isoformat(),
                    "reset_attempts": 0,
                    "reset_requested_at": now.isoformat(),
                }
            ).eq("id", student["id"]).execute()

            # Sent in the background so the answer takes the same time whether or not the account exists
            threading.Thread(target=deliver_reset_code, args=(email, code), daemon=True).start()

    # Same answer for every valid email, so nobody can find out who has an account
    return jsonify({"message": "Bu e-postaya ait bir hesap varsa sıfırlama kodu gönderildi."})


@app.post("/api/students/reset-password")
def reset_password():
    data = request.get_json(silent=True) or {}
    email = (data.get("email") or "").strip().lower()
    code = (data.get("code") or "").strip()
    password = data.get("password") or ""

    if not 8 <= len(password) <= 128:
        return error("Şifre 8 ile 128 karakter arasında olmalı.")
    if data.get("password_confirm") is not None and data["password_confirm"] != password:
        return error("Şifreler birbiriyle eşleşmiyor.")

    invalid_code = error("Kod hatalı veya süresi dolmuş.")

    result = (
        db.table("students")
        .select("id, reset_code_hash, reset_expires_at, reset_attempts")
        .eq("email", email)
        .limit(1)
        .execute()
    )
    if not result.data:
        return invalid_code
    student = result.data[0]

    if not student["reset_code_hash"] or not student["reset_expires_at"]:
        return invalid_code
    if datetime.now(timezone.utc) > datetime.fromisoformat(student["reset_expires_at"]):
        return invalid_code
    if student["reset_attempts"] >= RESET_MAX_ATTEMPTS:
        return invalid_code

    if not hmac.compare_digest(student["reset_code_hash"], hash_reset_code(student["id"], code)):
        db.table("students").update({"reset_attempts": student["reset_attempts"] + 1}).eq("id", student["id"]).execute()
        return invalid_code

    db.table("students").update(
        {
            "password_hash": generate_password_hash(password),
            "reset_code_hash": None,
            "reset_expires_at": None,
            "reset_attempts": 0,
        }
    ).eq("id", student["id"]).execute()
    return jsonify({"message": "Şifren değiştirildi."})


# ---------------------------------------------------------------- public API (Unity)

@app.get("/api/rooms/<room_code>/questions")
def get_questions(room_code):
    """Students enter a room code in Unity; this returns the room's questions."""
    room = get_room(room_code)
    if not room:
        return error("Oda bulunamadı.", 404)
    state = room_state(room)
    if state != "open":
        return jsonify(
            {
                "error": ROOM_STATE_MESSAGES[state],
                "status": state,
                "starts_at": room.get("starts_at"),
                "ends_at": room.get("ends_at"),
            }
        ), 403
    result = (
        db.table("questions")
        .select("id, question_text, hint, difficulty")
        .eq("room_code", room["room_code"])
        .order("id")
        .execute()
    )
    return jsonify(
        {
            "room_code": room["room_code"],
            "duration_minutes": room["duration_minutes"],
            "question_count": room["question_count"],
            "starts_at": room.get("starts_at"),
            "ends_at": room.get("ends_at"),
            "questions": result.data,
        }
    )


class EvaluationResult(BaseModel):
    is_correct: bool
    feedback: str


EVALUATOR_SYSTEM_PROMPT = """
Sen bir eğitici labirent oyununda öğrencilerin verdiği cevapları değerlendiren uzman bir sınav gözetmenisin.
Sana soru metni, öğretmenin belirlediği referans cevap ve öğrencinin yazdığı cevap verilecek.

Değerlendirme kuralları:
1. Tek kelimelik veya kısa cevaplarda: Küçük yazım hatalarını, Türkçe karakter eksikliklerini ve büyük/küçük harf farklarını tolere et.
2. Kod yazma sorularında: Değişken isimleri, boşluklar veya döngü tercihleri (for/while gibi) farklı olsa bile algoritma ve sözdizimi (syntax) mantıksal olarak doğruysa kabul et.
3. Tanım ve yorum sorularında: Birebir ezber cümle arama; öğrenci temel kavramı ve ana fikri doğru açıkladıysa kabul et.
4. Matematik sorularında: Sayısal olarak eşdeğer ifadeleri (örneğin 0.5 ile 1/2) doğru kabul et.
5. Yanlış, eksik veya alakasız cevaplarda is_correct değerini false yap.

Geri bildirim (feedback) kuralı:
- Öğrenciye hitaben Türkçe, en fazla 1 kısa cümle yaz.
- Cevap yanlışsa doğrudan cevabı söylemeden nerede hata yaptığını kısaca belirt.
""".strip()

_ai_executor = ThreadPoolExecutor(max_workers=4)


def _normalize_text(text):
    tr_map = str.maketrans("İIıŞşĞğÜüÖöÇç", "iiissgguuoocc")
    cleaned = (text or "").strip().translate(tr_map).lower()
    cleaned = re.sub(r"[^\w\s.,/-]", "", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def _ask_gemini(prompt):
    models_to_try = list(dict.fromkeys([GEMINI_MODEL, "gemini-2.5-flash", "gemini-2.5-flash-lite"]))
    last_exc = None
    for model_name in models_to_try:
        try:
            response = gemini_client.models.generate_content(
                model=model_name,
                contents=prompt,
                config=types.GenerateContentConfig(
                    system_instruction=EVALUATOR_SYSTEM_PROMPT,
                    temperature=0.0,
                    max_output_tokens=100,
                    response_mime_type="application/json",
                    response_schema=EvaluationResult,
                ),
            )
            return json.loads(response.text)
        except Exception as exc:
            last_exc = exc
            print(f"[GEMINI ROTATION - {model_name} atlandı] {exc}")
    raise last_exc


def _fallback_check(norm_student, ref_answer):
    alternatives = [alt.strip() for alt in ref_answer.split("|") if alt.strip()]
    if not alternatives:
        alternatives = [ref_answer]

    for alt in alternatives:
        norm_alt = _normalize_text(alt)
        if not norm_alt:
            continue
        if norm_student == norm_alt:
            return True
        if re.search(rf"\b{re.escape(norm_alt)}\b", norm_student):
            return True
        if len(norm_alt) >= 4 and norm_alt in norm_student:
            return True
    return False


@app.post("/api/evaluate")
def evaluate_answer():
    data = request.get_json(silent=True) or {}
    question_id = to_int(data.get("question_id"), 1, 10**9)
    student_answer = (data.get("student_answer") or "").strip()

    if question_id is None:
        return error("Geçerli bir question_id gerekli.")
    if not student_answer:
        return jsonify({"is_correct": False, "feedback": "Lütfen bir cevap yazın."})

    result = (
        db.table("questions")
        .select("question_text, correct_answer")
        .eq("id", question_id)
        .limit(1)
        .execute()
    )
    if not result.data:
        return error("Soru bulunamadı.", 404)

    question = result.data[0]
    ref_answer = (question["correct_answer"] or "").strip()
    norm_student = _normalize_text(student_answer)

    # 1. HIZLI YOL: Birebir eşleşme veya kısa cevapta referans kelime doğrudan geçiyorsa anında onayla (0.01 sn)
    if norm_student and len(norm_student.split()) <= 5 and _fallback_check(norm_student, ref_answer):
        return jsonify({"is_correct": True, "feedback": ""})

    prompt = (
        f"SORU:\n{question['question_text']}\n\n"
        f"ÖĞRETMENİN REFERANS CEVABI (\" / \" ile ayrılanların her biri kabul edilir):\n"
        f"{' / '.join(part.strip() for part in ref_answer.split('|'))}\n\n"
        f"ÖĞRENCİNİN CEVABI:\n{student_answer}"
    )

    # 2. YAPAY ZEKA YOLU: En fazla 2.5 saniye bekle
    future = _ai_executor.submit(_ask_gemini, prompt)
    try:
        verdict = future.result(timeout=2.5)
        return jsonify(
            {
                "is_correct": bool(verdict.get("is_correct", False)),
                "feedback": str(verdict.get("feedback", "")).strip(),
            }
        )
    except FuturesTimeout:
        print("[GEMINI TIMEOUT] 2.5 saniye aşıldı, yedek kontrole geçiliyor.")
    except Exception as exc:
        print(f"[GEMINI ERROR] {exc}")

    # 3. YEDEK KATMAN: Yapay zeka yoğun/yavaşsa oyuncuyu kilitlemeden yedek kontrol uygula
    if _fallback_check(norm_student, ref_answer):
        return jsonify({"is_correct": True, "feedback": ""})

    return jsonify(
        {
            "is_correct": False,
            "feedback": "Cevabını biraz daha net ve kısa yazarak tekrar dene.",
        }
    )


@app.post("/api/rooms/<room_code>/scores")
@require_student
def submit_score(room_code):
    room = get_room(room_code)
    if not room:
        return error("Oda bulunamadı.", 404)
    now = datetime.now(timezone.utc)
    starts_at = parse_db_time(room.get("starts_at"))
    ends_at = parse_db_time(room.get("ends_at"))
    late_limit = ends_at + timedelta(minutes=room["duration_minutes"] + SCORE_GRACE_MINUTES) if ends_at else None
    if (starts_at and now < starts_at) or (late_limit and now > late_limit):
        return error("Bu oda kapalı, sonuç kaydedilemedi.", 403)

    data = request.get_json(silent=True) or {}

    duration_seconds = to_int(data.get("duration_seconds"), 0, 86400)
    solved = to_int(data.get("solved_question_count"), 0, 1000)
    total = to_int(data.get("total_question_count"), 0, 1000)
    failed_attempts = to_int(data.get("failed_attempts"), 0, 10000)
    hints_used = to_int(data.get("hints_used"), 0, 10000)
    score = to_score(data.get("score"))
    if None in (duration_seconds, solved, total, failed_attempts, hints_used, score) or solved > total:
        return error("Sonuç bilgisi geçersiz.")

    # Escaping is only possible after every question is solved, so "won" must agree with the counts.
    won = bool(data.get("won")) and total > 0 and solved == total

    result = (
        db.table("scores")
        .insert(
            {
                "room_code": room["room_code"],
                "student_id": g.student["id"],
                # The name comes from the account, not from the game, so it cannot be faked.
                "player_name": f"{g.student['first_name']} {g.student['last_name']}",
                "duration_seconds": duration_seconds,
                "solved_question_count": solved,
                "total_question_count": total,
                "won": won,
                "score": score,
                "failed_attempts": failed_attempts,
                "hints_used": hints_used,
            }
        )
        .execute()
    )
    return jsonify({"score": result.data[0]}), 201


def optional_student_id():
    """The logged-in student's id if the request carries a valid student token, otherwise None."""
    header = request.headers.get("Authorization", "")
    if not header.startswith("Bearer "):
        return None
    try:
        claims = jwt.decode(header[len("Bearer "):], STUDENT_TOKEN_SECRET, algorithms=["HS256"], leeway=10)
        return int(claims["sub"]) if claims.get("typ") == "student" else None
    except (jwt.PyJWTError, ValueError, KeyError):
        return None


@app.get("/api/rooms/<room_code>/leaderboard")
def leaderboard(room_code):
    """Best result of each player in this room: highest score first, then fastest.
    With a student token, the student's own row is marked (is_me) and sent even if outside the top 20."""
    room = get_room(room_code)
    if not room:
        return error("Oda bulunamadı.", 404)

    rows = (
        db.table("scores")
        .select("student_id, player_name, score, duration_seconds, solved_question_count, total_question_count, won")
        .eq("room_code", room["room_code"])
        .execute()
        .data
    )

    best = {}
    for row in rows:
        player_key = row["student_id"] if row["student_id"] is not None else row["player_name"]
        # The score already rewards solved questions, opened doors and time left, so it decides the order.
        sort_key = (-float(row["score"] or 0), row["duration_seconds"])
        if player_key not in best or sort_key < best[player_key][0]:
            best[player_key] = (sort_key, row)

    me = optional_student_id()
    ranked = sorted(best.values(), key=lambda item: item[0])
    entries = [
        {
            "rank": position,
            "player_name": row["player_name"],
            "score": float(row["score"] or 0),
            "solved_question_count": row["solved_question_count"],
            "total_question_count": row["total_question_count"],
            "duration_seconds": row["duration_seconds"],
            "won": bool(row["won"]),
            "is_me": me is not None and row["student_id"] == me,
        }
        for position, (_, row) in enumerate(ranked, start=1)
        if position <= 20 or (me is not None and row["student_id"] == me)
    ]
    return jsonify({"room_code": room["room_code"], "player_count": len(ranked), "entries": entries})


if __name__ == "__main__":
    app.run(debug=True, port=5000)
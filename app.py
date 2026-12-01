import json
import logging
import secrets
import threading
import uuid
from datetime import datetime, timedelta, timezone
from functools import wraps
from pathlib import Path
from urllib.parse import urlencode

import msal
import pymysql
import requests
from cryptography.fernet import Fernet, InvalidToken
from flask import (
    Flask,
    abort,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from flask_session import Session
from pymysql.cursors import DictCursor

from config import (
    ADMIN_UPN,
    AUTHORITY,
    CLIENT_ID,
    CLIENT_SECRET,
    DATABASE_HOST,
    DATABASE_NAME,
    DATABASE_PASSWORD,
    DATABASE_PORT,
    DATABASE_USER,
    FLASK_SECRET_KEY,
    MAX_CONTENT_LENGTH,
    PUBLIC_BASE_URL,
    REDIRECT_PATH,
    SESSION_COOKIE_SECURE,
    TENANT_ID,
    TOKEN_CACHE_ENCRYPTION_KEY,
    TRUSTED_HOSTS,
)
from directory import (
    GRAPH_SCOPES,
    GRAPH_USERS_URL,
    DirectorySyncError,
    parse_users_page,
)
from quiz_bank import (
    QuestionBankError,
    score_answers,
    shuffle_question_choices,
    validate_question_bank,
)


app = Flask(__name__)
SESSION_DIRECTORY = Path(__file__).parent / "instance" / "sessions"
SESSION_DIRECTORY.mkdir(parents=True, exist_ok=True)
app.config.update(
    SECRET_KEY=FLASK_SECRET_KEY,
    MAX_CONTENT_LENGTH=MAX_CONTENT_LENGTH,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SECURE=SESSION_COOKIE_SECURE,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_TYPE="filesystem",
    SESSION_FILE_DIR=str(SESSION_DIRECTORY),
    SESSION_FILE_THRESHOLD=500,
    SESSION_USE_SIGNER=True,
    SESSION_ID_LENGTH=32,
    SESSION_PERMANENT=True,
    PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
    TRUSTED_HOSTS=TRUSTED_HOSTS,
)
Session(app)

CALLBACK_URL = PUBLIC_BASE_URL.rstrip("/") + REDIRECT_PATH
LOGOUT_REDIRECT_URL = PUBLIC_BASE_URL.rstrip("/") + "/"
_schema_lock = threading.Lock()
_schema_ready = False

try:
    Fernet(TOKEN_CACHE_ENCRYPTION_KEY.encode("ascii"))
except (ValueError, UnicodeEncodeError) as error:
    raise RuntimeError("TOKEN_CACHE_ENCRYPTION_KEY must be a valid Fernet key.") from error


def utc_now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def get_db_connection():
    connection = pymysql.connect(
        host=DATABASE_HOST,
        port=DATABASE_PORT,
        user=DATABASE_USER,
        password=DATABASE_PASSWORD,
        database=DATABASE_NAME,
        charset="utf8mb4",
        cursorclass=DictCursor,
        connect_timeout=5,
        autocommit=False,
    )
    with connection.cursor() as cursor:
        cursor.execute("SET time_zone = '+00:00'")
    return connection


class Database:
    def __enter__(self):
        self.connection = get_db_connection()
        self.cursor = self.connection.cursor()
        return self.cursor

    def __exit__(self, exception_type, *_):
        try:
            if exception_type is None:
                self.connection.commit()
            else:
                self.connection.rollback()
        finally:
            self.cursor.close()
            self.connection.close()
        return False


def ensure_schema():
    global _schema_ready
    if _schema_ready:
        return

    with _schema_lock:
        if _schema_ready:
            return

        schema_statements = (
            """
            CREATE TABLE IF NOT EXISTS users (
                oid VARCHAR(64) PRIMARY KEY,
                tenant_id VARCHAR(64) NOT NULL,
                email VARCHAR(255) NOT NULL,
                display_name VARCHAR(255) NOT NULL,
                role VARCHAR(16) NOT NULL DEFAULT 'user',
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL,
                INDEX idx_users_tenant (tenant_id)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
            """,
            """
            CREATE TABLE IF NOT EXISTS organization_members (
                oid VARCHAR(64) PRIMARY KEY,
                tenant_id VARCHAR(64) NOT NULL,
                email VARCHAR(255) NOT NULL,
                display_name VARCHAR(255) NOT NULL,
                is_current BOOLEAN NOT NULL DEFAULT TRUE,
                last_synced_at DATETIME NOT NULL,
                INDEX idx_org_members_tenant_current (tenant_id, is_current)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
            """,
            """
            CREATE TABLE IF NOT EXISTS directory_sync (
                tenant_id VARCHAR(64) PRIMARY KEY,
                synced_at DATETIME NOT NULL
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
            """,
            """
            CREATE TABLE IF NOT EXISTS courses (
                id VARCHAR(64) PRIMARY KEY,
                title VARCHAR(255) NOT NULL,
                question_bank JSON NOT NULL,
                updated_by VARCHAR(64) NULL,
                updated_at DATETIME NOT NULL
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
            """,
            """
            CREATE TABLE IF NOT EXISTS token_caches (
                user_oid VARCHAR(64) PRIMARY KEY,
                encrypted_cache MEDIUMTEXT NOT NULL,
                updated_at DATETIME NOT NULL,
                CONSTRAINT fk_token_cache_user
                    FOREIGN KEY (user_oid) REFERENCES users (oid)
                    ON DELETE CASCADE
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
            """,
            """
            CREATE TABLE IF NOT EXISTS attempts (
                id CHAR(36) PRIMARY KEY,
                user_oid VARCHAR(64) NOT NULL,
                course_id VARCHAR(64) NOT NULL,
                mode VARCHAR(16) NOT NULL,
                status VARCHAR(16) NOT NULL,
                started_at DATETIME NOT NULL,
                deadline_at DATETIME NULL,
                ended_at DATETIME NULL,
                score INT NULL,
                correct_count INT NULL,
                total_count INT NOT NULL,
                questions JSON NOT NULL,
                answers JSON NOT NULL,
                INDEX idx_attempt_user_course (user_oid, course_id),
                INDEX idx_attempt_tenant_progress (status, ended_at),
                CONSTRAINT fk_attempt_user
                    FOREIGN KEY (user_oid) REFERENCES users (oid)
                    ON DELETE CASCADE,
                CONSTRAINT fk_attempt_course
                    FOREIGN KEY (course_id) REFERENCES courses (id)
                    ON UPDATE CASCADE
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
            """,
        )

        with Database() as cursor:
            for statement in schema_statements:
                cursor.execute(statement)

            seed_path = Path(__file__).parent / "data" / "ms-102.json"
            if seed_path.is_file():
                seed_bank = validate_question_bank(
                    json.loads(seed_path.read_text(encoding="utf-8"))
                )
                cursor.execute(
                    "SELECT title, question_bank FROM courses WHERE id = %s",
                    (seed_bank["id"],),
                )
                existing_course = cursor.fetchone()
                if existing_course is None:
                    cursor.execute(
                        """
                        INSERT INTO courses (id, title, question_bank, updated_at)
                        VALUES (%s, %s, %s, %s)
                        """,
                        (
                            seed_bank["id"],
                            seed_bank["title"],
                            json.dumps(seed_bank, ensure_ascii=False),
                            utc_now(),
                        ),
                    )
                else:
                    existing_bank = db_json(existing_course["question_bank"])
                    has_replacement_characters = (
                        "?" in existing_course["title"]
                        or any(
                            "?" in question.get("domain", "")
                            for question in existing_bank.get("questions", [])
                        )
                    )
                    if has_replacement_characters:
                        cursor.execute(
                            """
                            UPDATE courses
                            SET title = %s, question_bank = %s, updated_at = %s
                            WHERE id = %s
                            """,
                            (
                                seed_bank["title"],
                                json.dumps(seed_bank, ensure_ascii=False),
                                utc_now(),
                                seed_bank["id"],
                            ),
                        )
        _schema_ready = True


def db_json(value):
    if isinstance(value, bytes):
        value = value.decode("utf-8")
    return json.loads(value) if isinstance(value, str) else value


def create_msal_app(token_cache=None):
    if not CLIENT_ID or not CLIENT_SECRET or not TENANT_ID:
        raise RuntimeError(
            "Set CLIENT_ID, CLIENT_SECRET and TENANT_ID in the local .env file."
        )
    return msal.ConfidentialClientApplication(
        CLIENT_ID,
        authority=AUTHORITY,
        client_credential=CLIENT_SECRET,
        token_cache=token_cache,
    )


def load_token_cache(user_oid):
    cache = msal.SerializableTokenCache()
    with Database() as cursor:
        cursor.execute(
            "SELECT encrypted_cache FROM token_caches WHERE user_oid = %s",
            (user_oid,),
        )
        row = cursor.fetchone()

    if row is not None:
        try:
            encrypted = row["encrypted_cache"].encode("ascii")
            serialized = Fernet(TOKEN_CACHE_ENCRYPTION_KEY.encode("ascii")).decrypt(
                encrypted
            )
        except (InvalidToken, ValueError, UnicodeEncodeError) as error:
            app.logger.error("Unable to decrypt MSAL token cache for user %s", user_oid)
            raise RuntimeError("The stored Microsoft token cache is invalid.") from error
        cache.deserialize(serialized.decode("utf-8"))
    return cache


def store_token_cache(cursor, user_oid, cache):
    encrypted = Fernet(TOKEN_CACHE_ENCRYPTION_KEY.encode("ascii")).encrypt(
        cache.serialize().encode("utf-8")
    )
    cursor.execute(
        """
        INSERT INTO token_caches (user_oid, encrypted_cache, updated_at)
        VALUES (%s, %s, %s)
        ON DUPLICATE KEY UPDATE
            encrypted_cache = VALUES(encrypted_cache),
            updated_at = VALUES(updated_at)
        """,
        (user_oid, encrypted.decode("ascii"), utc_now()),
    )


def get_graph_access_token(user):
    cache = load_token_cache(user["oid"])
    client = create_msal_app(cache)
    account = next(
        (
            candidate
            for candidate in client.get_accounts()
            if candidate.get("local_account_id") == user["oid"]
        ),
        None,
    )
    if account is None:
        raise DirectorySyncError(
            "Không tìm thấy phiên MSAL của bạn. Hãy đăng xuất rồi đăng nhập lại."
        )

    result = client.acquire_token_silent(GRAPH_SCOPES, account=account)
    if not result or not result.get("access_token"):
        raise DirectorySyncError(
            "Chưa có quyền đọc danh bạ Microsoft Graph. Quản trị viên tenant cần "
            "cấp admin consent cho User.ReadBasic.All; sau đó hãy đăng xuất và "
            "đăng nhập lại."
        )

    if cache.has_state_changed:
        with Database() as cursor:
            store_token_cache(cursor, user["oid"], cache)
    return result["access_token"]


def fetch_directory_members(user):
    access_token = get_graph_access_token(user)
    headers = {"Authorization": "Bearer " + access_token}
    next_url = GRAPH_USERS_URL
    params = {
        "$select": "id,displayName,userPrincipalName,mail",
        "$top": "999",
    }
    visited_urls = set()
    members_by_oid = {}

    while next_url:
        if next_url in visited_urls:
            raise DirectorySyncError("Microsoft Graph returned a repeated page link.")
        visited_urls.add(next_url)
        response = requests.get(
            next_url,
            params=params,
            headers=headers,
            timeout=(5, 20),
            allow_redirects=False,
        )
        if response.status_code == 401:
            raise DirectorySyncError(
                "Microsoft Graph từ chối phiên đăng nhập. Hãy đăng xuất rồi đăng nhập lại."
            )
        if response.status_code == 403:
            raise DirectorySyncError(
                "Tài khoản ứng dụng chưa được tenant admin cấp quyền "
                "User.ReadBasic.All."
            )
        if response.status_code != 200:
            app.logger.warning(
                "Microsoft Graph directory query failed with HTTP %s.",
                response.status_code,
            )
            raise DirectorySyncError(
                f"Microsoft Graph trả về lỗi HTTP {response.status_code}."
            )
        try:
            payload = response.json()
        except ValueError as error:
            raise DirectorySyncError(
                "Không đọc được dữ liệu danh bạ Microsoft Graph."
            ) from error
        page, next_url = parse_users_page(payload)
        for member in page:
            member["tenant_id"] = user["tenant_id"]
            members_by_oid[member["oid"]] = member
        params = None

    return list(members_by_oid.values())


def sync_directory_members(tenant_id, members):
    synced_at = utc_now()
    with Database() as cursor:
        cursor.execute(
            "UPDATE organization_members SET is_current = FALSE WHERE tenant_id = %s",
            (tenant_id,),
        )
        if members:
            cursor.executemany(
                """
                INSERT INTO organization_members
                    (oid, tenant_id, email, display_name, is_current, last_synced_at)
                VALUES (%s, %s, %s, %s, TRUE, %s)
                ON DUPLICATE KEY UPDATE
                    tenant_id = VALUES(tenant_id),
                    email = VALUES(email),
                    display_name = VALUES(display_name),
                    is_current = TRUE,
                    last_synced_at = VALUES(last_synced_at)
                """,
                [
                    (
                        member["oid"],
                        tenant_id,
                        member["email"],
                        member["display_name"],
                        synced_at,
                    )
                    for member in members
                ],
            )
        cursor.execute(
            """
            INSERT INTO directory_sync (tenant_id, synced_at)
            VALUES (%s, %s)
            ON DUPLICATE KEY UPDATE synced_at = VALUES(synced_at)
            """,
            (tenant_id, synced_at),
        )


def get_directory_sync_time(tenant_id):
    with Database() as cursor:
        cursor.execute(
            "SELECT synced_at FROM directory_sync WHERE tenant_id = %s",
            (tenant_id,),
        )
        row = cursor.fetchone()
    return row["synced_at"] if row else None


def csrf_token():
    token = session.get("_csrf_token")
    if token is None:
        token = secrets.token_urlsafe(32)
        session["_csrf_token"] = token
    return token


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("user"):
            return redirect(url_for("login"))
        return view(*args, **kwargs)

    return wrapped


def admin_required(view):
    @wraps(view)
    @login_required
    def wrapped(*args, **kwargs):
        user = session["user"]
        with Database() as cursor:
            cursor.execute("SELECT role FROM users WHERE oid = %s", (user["oid"],))
            row = cursor.fetchone()
        if row is None or row["role"] != "admin":
            abort(403)
        return view(*args, **kwargs)

    return wrapped


def get_course(course_id):
    with Database() as cursor:
        cursor.execute(
            "SELECT id, title, question_bank FROM courses WHERE id = %s",
            (course_id,),
        )
        row = cursor.fetchone()
    if row is None:
        abort(404)
    bank = db_json(row["question_bank"])
    return bank


def get_owned_attempt(attempt_id, user_oid):
    with Database() as cursor:
        cursor.execute(
            "SELECT * FROM attempts WHERE id = %s AND user_oid = %s",
            (attempt_id, user_oid),
        )
        attempt = cursor.fetchone()
    if attempt is None:
        abort(404)
    attempt["questions"] = db_json(attempt["questions"])
    attempt["answers"] = db_json(attempt["answers"])
    return attempt


def clean_answers(raw_answers, questions):
    if not isinstance(raw_answers, dict):
        raise ValueError("Answers must be an object.")

    cleaned = {}
    for key, selected in raw_answers.items():
        if not isinstance(key, str) or not key.isdecimal():
            raise ValueError("Invalid question number.")
        question_index = int(key)
        if question_index >= len(questions):
            raise ValueError("Question number is outside this attempt.")
        if not isinstance(selected, list):
            raise ValueError("Each answer must be a list of choice numbers.")
        choice_count = len(questions[question_index]["choices"])
        if (
            len(selected) > choice_count
            or any(
                isinstance(choice, bool)
                or not isinstance(choice, int)
                or choice < 0
                or choice >= choice_count
                for choice in selected
            )
            or len(set(selected)) != len(selected)
        ):
            raise ValueError("One or more selected choices are invalid.")
        cleaned[str(question_index)] = sorted(selected)
    return cleaned


def public_questions(questions):
    return [
        {
            "id": question["id"],
            "domain": question["domain"],
            "question": question["question"],
            "choices": question["choices"],
            "answer_count": len(question["correct"]),
        }
        for question in questions
    ]


@app.before_request
def prepare_request():
    ensure_schema()
    csrf_token()
    if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
        provided = request.form.get("csrf_token") or request.headers.get(
            "X-CSRF-Token"
        )
        expected = session.get("_csrf_token", "")
        if not provided or not secrets.compare_digest(provided, expected):
            if request.endpoint == "logout":
                app.logger.info(
                    "Rejected logout request with an invalid or expired CSRF token."
                )
                flash(
                    "Phiên đăng xuất đã hết hạn. Vui lòng thử lại.",
                    "error",
                )
                target = "dashboard" if session.get("user") else "index"
                return redirect(url_for(target))
            abort(400, description="CSRF validation failed.")


@app.after_request
def add_security_headers(response):
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; "
        "base-uri 'self'; "
        "form-action 'self'; "
        "frame-ancestors 'none'; "
        "object-src 'none'; "
        "script-src 'self'; "
        "style-src 'self'; "
        "img-src 'self' data:; "
        "connect-src 'self'"
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    response.headers["Cache-Control"] = "no-store"
    if SESSION_COOKIE_SECURE:
        response.headers["Strict-Transport-Security"] = (
            "max-age=31536000; includeSubDomains"
        )
    return response


@app.context_processor
def inject_template_values():
    return {
        "csrf_token": csrf_token,
        "current_user": session.get("user"),
    }


@app.get("/")
def index():
    if session.get("user"):
        return redirect(url_for("dashboard"))
    return render_template("index.html")


@app.get("/login")
def login():
    existing_user = session.get("user")
    cache = (
        load_token_cache(existing_user["oid"])
        if existing_user and existing_user.get("oid")
        else msal.SerializableTokenCache()
    )
    session.clear()
    session.permanent = True
    flow = create_msal_app(cache).initiate_auth_code_flow(
        scopes=GRAPH_SCOPES,
        redirect_uri=CALLBACK_URL,
    )
    if not flow.get("auth_uri"):
        app.logger.error("Microsoft authorization flow could not be created.")
        abort(502)
    session["auth_flow"] = flow
    session["auth_cache_oid"] = (
        existing_user["oid"] if existing_user and existing_user.get("oid") else None
    )
    return redirect(flow["auth_uri"])


@app.get("/getAToken")
def authorized():
    if "error" in request.args:
        app.logger.warning("Microsoft sign-in was rejected.")
        session.pop("auth_flow", None)
        session.pop("auth_cache_oid", None)
        flash("Đăng nhập Microsoft không thành công. Vui lòng thử lại.", "error")
        return redirect(url_for("index"))

    flow = session.pop("auth_flow", None)
    cache_oid = session.pop("auth_cache_oid", None)
    if not flow:
        abort(400, description="The sign-in session has expired. Start again.")

    cache = load_token_cache(cache_oid) if cache_oid else msal.SerializableTokenCache()
    try:
        result = create_msal_app(cache).acquire_token_by_auth_code_flow(
            flow,
            request.args,
        )
    except ValueError:
        app.logger.warning("Microsoft OAuth state validation failed.")
        abort(400, description="Microsoft sign-in state validation failed.")
    if "error" in result:
        app.logger.warning("Microsoft token exchange failed: %s", result["error"])
        flash("Không thể hoàn tất đăng nhập Microsoft. Vui lòng thử lại.", "error")
        return redirect(url_for("index"))

    claims = result.get("id_token_claims") or {}
    oid = claims.get("oid")
    tenant_id = claims.get("tid", "")
    email = (
        claims.get("preferred_username")
        or claims.get("email")
        or claims.get("upn")
        or ""
    ).strip()
    if (
        not oid
        or not email
        or not tenant_id
        or tenant_id.casefold() != TENANT_ID.casefold()
    ):
        app.logger.warning("Microsoft returned an identity outside the configured tenant.")
        abort(403, description="This account is not part of the configured organization.")

    display_name = (claims.get("name") or email)[:255]
    normalized_email = email.casefold()
    admin_email = ADMIN_UPN.strip().casefold()
    now = utc_now()

    with Database() as cursor:
        role = "admin" if normalized_email == admin_email else "user"
        cursor.execute(
            """
            INSERT INTO users
                (oid, tenant_id, email, display_name, role, created_at, updated_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON DUPLICATE KEY UPDATE
                tenant_id = VALUES(tenant_id),
                email = VALUES(email),
                display_name = VALUES(display_name),
                role = VALUES(role),
                updated_at = VALUES(updated_at)
            """,
            (oid, tenant_id, email, display_name, role, now, now),
        )
        store_token_cache(cursor, oid, cache)

    session.clear()
    session.permanent = True
    session["user"] = {
        "oid": oid,
        "tenant_id": tenant_id,
        "email": email,
        "name": display_name,
        "role": role,
    }
    csrf_token()
    app.session_interface.regenerate(session)
    return redirect(url_for("dashboard"))


@app.post("/logout")
@login_required
def logout():
    oid = session["user"]["oid"]
    session.clear()
    with Database() as cursor:
        cursor.execute("DELETE FROM token_caches WHERE user_oid = %s", (oid,))
    logout_url = AUTHORITY + "/oauth2/v2.0/logout?" + urlencode(
        {"post_logout_redirect_uri": LOGOUT_REDIRECT_URL}
    )
    return redirect(logout_url)


@app.get("/dashboard")
@login_required
def dashboard():
    user = session["user"]
    with Database() as cursor:
        cursor.execute(
            """
            SELECT c.id, c.title, c.question_bank,
                   COALESCE(a.attempts, 0) AS attempts,
                   a.best_score,
                   a.last_attempt
            FROM courses AS c
            LEFT JOIN (
                SELECT course_id, COUNT(*) AS attempts,
                       MAX(score) AS best_score, MAX(ended_at) AS last_attempt
                FROM attempts
                WHERE user_oid = %s AND status = 'completed'
                GROUP BY course_id
            ) AS a ON a.course_id = c.id
            ORDER BY c.title
            """,
            (user["oid"],),
        )
        course_rows = cursor.fetchall()
        cursor.execute(
            """
            SELECT id, course_id, mode, started_at, deadline_at
            FROM attempts
            WHERE user_oid = %s AND status = 'in_progress'
            ORDER BY started_at DESC
            """,
            (user["oid"],),
        )
        active_rows = cursor.fetchall()
    active_by_course = {}
    for row in active_rows:
        active_by_course.setdefault(row["course_id"], row)

    courses = []
    for row in course_rows:
        bank = db_json(row["question_bank"])
        courses.append(
            {
                "id": row["id"],
                "title": row["title"],
                "question_count": len(bank["questions"]),
                "attempts": row["attempts"],
                "best_score": row["best_score"],
                "last_attempt": row["last_attempt"],
                "active_attempt": active_by_course.get(row["id"]),
            }
        )
    return render_template("dashboard.html", user=user, courses=courses)


@app.get("/courses/<course_id>")
@login_required
def course(course_id):
    bank = get_course(course_id)
    return render_template("course.html", bank=bank)


@app.post("/attempts/start")
@login_required
def start_attempt():
    course_id = request.form.get("course_id", "")
    mode = request.form.get("mode", "")
    bank = get_course(course_id)
    questions = bank["questions"]

    if mode == "full":
        chosen = shuffle_question_choices(questions)
        deadline = None
    elif mode == "mock":
        try:
            duration = int(request.form.get("duration_minutes", "60"))
            requested_count = request.form.get("question_count", "50")
            count = len(questions) if requested_count == "all" else int(requested_count)
        except ValueError:
            abort(400, description="Invalid mock exam settings.")
        if not 5 <= duration <= 240 or count < 1:
            abort(400, description="Mock duration or question count is out of range.")
        count = min(count, len(questions))
        chosen = shuffle_question_choices(
            secrets.SystemRandom().sample(questions, count)
        )
        deadline = utc_now() + timedelta(minutes=duration)
    else:
        abort(400, description="Choose a supported practice mode.")

    attempt_id = str(uuid.uuid4())
    started_at = utc_now()
    with Database() as cursor:
        cursor.execute(
            """
            INSERT INTO attempts
                (id, user_oid, course_id, mode, status, started_at,
                 deadline_at, total_count, questions, answers)
            VALUES (%s, %s, %s, %s, 'in_progress', %s, %s, %s, %s, %s)
            """,
            (
                attempt_id,
                session["user"]["oid"],
                course_id,
                mode,
                started_at,
                deadline,
                len(chosen),
                json.dumps(chosen, ensure_ascii=False),
                "{}",
            ),
        )
    return redirect(url_for("attempt", attempt_id=attempt_id))


@app.get("/attempts/<attempt_id>")
@login_required
def attempt(attempt_id):
    current = get_owned_attempt(attempt_id, session["user"]["oid"])
    if current["status"] == "completed":
        return redirect(url_for("attempt_result", attempt_id=attempt_id))
    if current["deadline_at"] and utc_now() >= current["deadline_at"]:
        with Database() as cursor:
            score = score_answers(current["questions"], current["answers"])
            cursor.execute(
                """
                UPDATE attempts
                SET status = 'completed', ended_at = %s, score = %s,
                    correct_count = %s
                WHERE id = %s AND user_oid = %s AND status = 'in_progress'
                """,
                (
                    utc_now(),
                    score["score"],
                    score["correct_count"],
                    attempt_id,
                    session["user"]["oid"],
                ),
            )
        return redirect(url_for("attempt_result", attempt_id=attempt_id))
    return render_template(
        "attempt.html",
        attempt=current,
        questions=public_questions(current["questions"]),
    )


@app.post("/attempts/<attempt_id>/save")
@login_required
def save_attempt(attempt_id):
    current = get_owned_attempt(attempt_id, session["user"]["oid"])
    if current["status"] != "in_progress":
        return jsonify(error="This attempt has already ended."), 409
    if current["deadline_at"] and utc_now() >= current["deadline_at"]:
        return jsonify(error="The mock exam time has expired."), 409

    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify(error="Invalid answer payload."), 400
    try:
        answers = clean_answers(payload.get("answers"), current["questions"])
    except ValueError as error:
        return jsonify(error=str(error)), 400

    with Database() as cursor:
        cursor.execute(
            """
            UPDATE attempts SET answers = %s
            WHERE id = %s AND user_oid = %s AND status = 'in_progress'
            """,
            (
                json.dumps(answers),
                attempt_id,
                session["user"]["oid"],
            ),
        )
        if cursor.rowcount != 1:
            cursor.execute(
                "SELECT status FROM attempts WHERE id = %s AND user_oid = %s",
                (attempt_id, session["user"]["oid"]),
            )
            latest = cursor.fetchone()
            if latest is None or latest["status"] != "in_progress":
                return jsonify(error="This attempt has already ended."), 409
    return jsonify(saved=True)


@app.post("/attempts/<attempt_id>/check")
@login_required
def check_practice_answer(attempt_id):
    current = get_owned_attempt(attempt_id, session["user"]["oid"])
    if current["status"] != "in_progress":
        return jsonify(error="Bài làm này đã kết thúc."), 409
    if current["mode"] != "full":
        return jsonify(error="Chỉ chế độ luyện tập mới chấm từng câu."), 403

    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify(error="Dữ liệu câu trả lời không hợp lệ."), 400
    question_index = payload.get("question_index")
    if (
        isinstance(question_index, bool)
        or not isinstance(question_index, int)
        or question_index < 0
        or question_index >= len(current["questions"])
    ):
        return jsonify(error="Số thứ tự câu hỏi không hợp lệ."), 400

    try:
        selected = clean_answers(
            {str(question_index): payload.get("selected")},
            current["questions"],
        )[str(question_index)]
    except (ValueError, KeyError) as error:
        return jsonify(error=str(error)), 400

    question = current["questions"][question_index]
    if len(selected) != len(question["correct"]):
        return jsonify(
            error=f"Hãy chọn đủ {len(question['correct'])} đáp án rồi kiểm tra."
        ), 400

    answers = dict(current["answers"])
    answers[str(question_index)] = selected
    with Database() as cursor:
        cursor.execute(
            """
            UPDATE attempts SET answers = %s
            WHERE id = %s AND user_oid = %s AND status = 'in_progress'
            """,
            (
                json.dumps(answers),
                attempt_id,
                session["user"]["oid"],
            ),
        )
        if cursor.rowcount == 0:
            cursor.execute(
                "SELECT status FROM attempts WHERE id = %s AND user_oid = %s",
                (attempt_id, session["user"]["oid"]),
            )
            latest = cursor.fetchone()
            if latest is None or latest["status"] != "in_progress":
                return jsonify(error="Bài làm này đã kết thúc."), 409

    return jsonify(
        is_correct=selected == sorted(question["correct"]),
        correct_choices=question["correct"],
        explanation=question.get("explanation", ""),
    )


@app.post("/attempts/<attempt_id>/submit")
@login_required
def submit_attempt(attempt_id):
    current = get_owned_attempt(attempt_id, session["user"]["oid"])
    if current["status"] == "completed":
        return jsonify(redirect=url_for("attempt_result", attempt_id=attempt_id))

    payload = request.get_json(silent=True) or {}
    if not isinstance(payload, dict):
        return jsonify(error="Invalid answer payload."), 400
    deadline_expired = (
        current["deadline_at"] is not None
        and utc_now() >= current["deadline_at"]
    )
    raw_answers = (
        current["answers"]
        if deadline_expired
        else payload.get("answers", current["answers"])
    )
    try:
        answers = clean_answers(raw_answers, current["questions"])
    except ValueError as error:
        return jsonify(error=str(error)), 400

    score = score_answers(current["questions"], answers)
    ended_at = utc_now()
    with Database() as cursor:
        cursor.execute(
            """
            UPDATE attempts
            SET answers = %s, status = 'completed', ended_at = %s,
                score = %s, correct_count = %s
            WHERE id = %s AND user_oid = %s AND status = 'in_progress'
            """,
            (
                json.dumps(answers),
                ended_at,
                score["score"],
                score["correct_count"],
                attempt_id,
                session["user"]["oid"],
            ),
        )
    return jsonify(redirect=url_for("attempt_result", attempt_id=attempt_id))


@app.get("/attempts/<attempt_id>/result")
@login_required
def attempt_result(attempt_id):
    current = get_owned_attempt(attempt_id, session["user"]["oid"])
    if current["status"] != "completed":
        return redirect(url_for("attempt", attempt_id=attempt_id))

    correct = current["correct_count"] or 0
    total = current["total_count"]
    score = current["score"] or 0
    by_domain = {}
    review = []
    for index, question in enumerate(current["questions"]):
        selected = current["answers"].get(str(index), [])
        is_correct = sorted(selected) == sorted(question["correct"])
        domain = question["domain"]
        stats = by_domain.setdefault(domain, {"correct": 0, "total": 0})
        stats["total"] += 1
        stats["correct"] += int(is_correct)
        review.append(
            {
                **question,
                "selected": selected,
                "is_correct": is_correct,
            }
        )
    return render_template(
        "result.html",
        attempt=current,
        score=score,
        correct=correct,
        total=total,
        by_domain=by_domain,
        review=review,
    )


@app.get("/organization")
@login_required
def organization():
    tenant_id = session["user"]["tenant_id"]
    directory_error = None
    synced_at = get_directory_sync_time(tenant_id)
    if synced_at is None or utc_now() - synced_at >= timedelta(minutes=15):
        try:
            members = fetch_directory_members(session["user"])
            sync_directory_members(tenant_id, members)
            synced_at = get_directory_sync_time(tenant_id)
        except DirectorySyncError as error:
            app.logger.warning("Microsoft Graph directory sync failed: %s", error)
            directory_error = str(error)
        except requests.RequestException as error:
            status = error.response.status_code if error.response is not None else None
            app.logger.error(
                "Microsoft Graph directory request failed (HTTP %s).",
                status,
            )
            directory_error = (
                "Không thể kết nối Microsoft Graph để cập nhật danh bạ. "
                "Dữ liệu hiển thị là lần đồng bộ thành công gần nhất."
            )
        synced_at = get_directory_sync_time(tenant_id)

    with Database() as cursor:
        cursor.execute(
            """
            SELECT member.oid, member.display_name, member.email,
                   c.id AS course_id, c.title AS course_title,
                   SUM(CASE WHEN a.status = 'completed' THEN 1 ELSE 0 END)
                       AS attempts,
                   SUM(CASE WHEN a.status = 'in_progress' THEN 1 ELSE 0 END)
                       AS active_attempts,
                   MAX(CASE WHEN a.status = 'completed' THEN a.score END)
                       AS best_score,
                   MAX(CASE WHEN a.status = 'completed' THEN a.ended_at END)
                       AS last_attempt
            FROM organization_members AS member
            LEFT JOIN courses AS c ON 1 = 1
            LEFT JOIN attempts AS a
                ON a.user_oid = member.oid
                AND a.course_id = c.id
            WHERE member.tenant_id = %s AND member.is_current = TRUE
            GROUP BY member.oid, member.display_name, member.email, c.id, c.title
            ORDER BY member.display_name, c.title
            """,
            (tenant_id,),
        )
        rows = cursor.fetchall()

    people = {}
    for row in rows:
        person = people.setdefault(
            row["oid"],
            {
                "oid": row["oid"],
                "name": row["display_name"],
                "email": row["email"],
                "courses": [],
                "attempts": 0,
                "active_attempts": 0,
            },
        )
        if row["course_id"] is not None:
            person["courses"].append(
                {
                    "id": row["course_id"],
                    "title": row["course_title"],
                    "attempts": row["attempts"],
                    "active_attempts": row["active_attempts"],
                    "best_score": row["best_score"],
                    "last_attempt": row["last_attempt"],
                }
            )
            person["attempts"] += row["attempts"]
            person["active_attempts"] += row["active_attempts"]
    return (
        render_template(
            "organization.html",
            people=list(people.values()),
            directory_error=directory_error,
            directory_synced_at=synced_at,
        ),
        503 if directory_error else 200,
    )


def render_user_profile(user_oid, tenant_id, is_self=False):
    with Database() as cursor:
        cursor.execute(
            """
            SELECT member.oid, member.display_name, member.email,
                   app_user.role, app_user.created_at
            FROM organization_members AS member
            LEFT JOIN users AS app_user
                ON app_user.oid = member.oid
                AND app_user.tenant_id = member.tenant_id
            WHERE member.oid = %s
                AND member.tenant_id = %s
                AND member.is_current = TRUE
            """,
            (user_oid, tenant_id),
        )
        person = cursor.fetchone()
        if person is None:
            cursor.execute(
                """
                SELECT oid, display_name, email, role, created_at
                FROM users
                WHERE oid = %s AND tenant_id = %s
                """,
                (user_oid, tenant_id),
            )
            person = cursor.fetchone()
        if person is None:
            abort(404)

        cursor.execute(
            """
            SELECT c.id, c.title,
                   COUNT(CASE WHEN a.status = 'completed' THEN 1 END)
                       AS completed_attempts,
                   COUNT(CASE WHEN a.status = 'in_progress' THEN 1 END)
                       AS active_attempts,
                   MAX(CASE WHEN a.status = 'completed' THEN a.score END)
                       AS best_score,
                   MAX(COALESCE(a.ended_at, a.started_at))
                       AS last_activity_at
            FROM courses AS c
            LEFT JOIN attempts AS a
                ON a.course_id = c.id AND a.user_oid = %s
            GROUP BY c.id, c.title
            ORDER BY c.title
            """,
            (user_oid,),
        )
        courses = cursor.fetchall()
        cursor.execute(
            """
            SELECT id, course_id, total_count, answers
            FROM attempts
            WHERE user_oid = %s AND status = 'in_progress'
            ORDER BY started_at DESC
            """,
            (user_oid,),
        )
        active_attempts = cursor.fetchall()
        cursor.execute(
            """
            SELECT a.id, a.mode, a.status, a.started_at, a.ended_at,
                   a.score, a.correct_count, a.total_count, c.title
            FROM attempts AS a
            JOIN courses AS c ON c.id = a.course_id
            WHERE a.user_oid = %s
            ORDER BY a.started_at DESC
            LIMIT 50
            """,
            (user_oid,),
        )
        attempts = cursor.fetchall()

    active_progress = {}
    for attempt_row in active_attempts:
        answers = db_json(attempt_row["answers"])
        answered_count = sum(bool(answer) for answer in answers.values())
        total_count = attempt_row["total_count"]
        active_progress.setdefault(
            attempt_row["id"],
            {
                "answered": answered_count,
                "total": total_count,
                "percent": round(answered_count * 100 / total_count)
                if total_count
                else 0,
            },
        )

    course_progress = {}
    for course in courses:
        course_progress[course["id"]] = {
            "status": (
                "in_progress"
                if course["active_attempts"]
                else "completed"
                if course["completed_attempts"]
                else "not_started"
            ),
            "progress": next(
                (
                    active_progress[row["id"]]
                    for row in active_attempts
                    if row["course_id"] == course["id"]
                ),
                None,
            ),
        }

    return render_template(
        "admin_user_profile.html",
        person=person,
        courses=courses,
        course_progress=course_progress,
        attempts=attempts,
        active_progress=active_progress,
        completed_attempts=sum(course["completed_attempts"] for course in courses),
        active_course_count=sum(bool(course["active_attempts"]) for course in courses),
        completed_course_count=sum(
            bool(course["completed_attempts"]) for course in courses
        ),
        is_self=is_self,
        back_url=url_for("dashboard") if is_self else url_for("organization"),
    )


@app.get("/account")
@login_required
def account():
    user = session["user"]
    return render_user_profile(user["oid"], user["tenant_id"], is_self=True)


@app.get("/admin/users/<user_oid>")
@admin_required
def admin_user_profile(user_oid):
    return render_user_profile(user_oid, session["user"]["tenant_id"])


@app.route("/admin/questions", methods=["GET", "POST"])
@admin_required
def admin_questions():
    if request.method == "POST":
        uploaded = request.files.get("question_file")
        if uploaded is None or not uploaded.filename:
            flash("Vui lòng chọn tệp JSON để tải lên.", "error")
            return redirect(url_for("admin_questions"))

        try:
            payload = json.loads(uploaded.read().decode("utf-8-sig"))
            bank = validate_question_bank(payload)
        except (UnicodeDecodeError, json.JSONDecodeError, QuestionBankError) as error:
            flash(f"Tệp câu hỏi không hợp lệ: {error}", "error")
            return redirect(url_for("admin_questions"))

        with Database() as cursor:
            cursor.execute(
                """
                INSERT INTO courses (id, title, question_bank, updated_by, updated_at)
                VALUES (%s, %s, %s, %s, %s)
                ON DUPLICATE KEY UPDATE
                    title = VALUES(title),
                    question_bank = VALUES(question_bank),
                    updated_by = VALUES(updated_by),
                    updated_at = VALUES(updated_at)
                """,
                (
                    bank["id"],
                    bank["title"],
                    json.dumps(bank, ensure_ascii=False),
                    session["user"]["oid"],
                    utc_now(),
                ),
            )
        flash(
            f"Đã cập nhật bộ đề {bank['id']} với {len(bank['questions'])} câu hỏi.",
            "success",
        )
        return redirect(url_for("admin_questions"))

    with Database() as cursor:
        cursor.execute("SELECT id, title, updated_at FROM courses ORDER BY id")
        courses = cursor.fetchall()
    return render_template("admin.html", courses=courses)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    app.run(debug=False, port=5000)

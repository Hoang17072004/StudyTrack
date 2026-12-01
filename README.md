# StudyTrack

Flask app for Microsoft Entra ID sign-in, certification practice, progress tracking, and administrator-managed question banks. Question banks are uploaded by an administrator; exam question content is not included in this public repository.

## Local setup with XAMPP

1. Start MySQL in XAMPP and create the database and a dedicated app user in phpMyAdmin:

   ```sql
   CREATE DATABASE quiz_practice CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
   CREATE USER 'quiz_app'@'127.0.0.1' IDENTIFIED BY 'use-a-unique-long-password';
   GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, INDEX, REFERENCES
     ON quiz_practice.* TO 'quiz_app'@'127.0.0.1';
   FLUSH PRIVILEGES;
   ```

2. Register a **single-tenant web application** in Microsoft Entra ID. Add the redirect URI `http://localhost:5000/getAToken` under the Web platform. Add the delegated Microsoft Graph permissions `User.Read` and `User.ReadBasic.All`, then have a tenant administrator grant admin consent. `User.ReadBasic.All` is used only to list basic directory profiles so the organization progress page can include people who have not signed in or started a course. Copy the application ID, tenant ID, and a client secret value.
3. If `.env` does not exist, copy `.env.example` to `.env`. If it already exists, keep its Microsoft credentials and add the `DB_*` settings from `.env.example` rather than overwriting it. Set the same dedicated database password used in step 1. Keep `.env` private and out of source control. The configured admin UPN is `hoang@DMCINDUSTRIE.onmicrosoft.com`.
4. Generate `FLASK_SECRET_KEY`, for example:

   ```powershell
   .\venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(48))"
   ```

   If `TOKEN_CACHE_ENCRYPTION_KEY` is blank, the app derives a separate Fernet key from `FLASK_SECRET_KEY`. If you set an explicit Fernet key, generate it with:

   ```powershell
   .\venv\Scripts\python.exe -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
   ```

5. Install and start the app:

   ```powershell
   .\venv\Scripts\python.exe -m pip install -r requirements.txt
   .\venv\Scripts\python.exe app.py
   ```

   Open `http://localhost:5000`. On first request the app creates its tables and imports `data/ms-102.json` only if you have placed your own authorized copy in that location. The public repository intentionally excludes that question bank; an administrator can upload question banks from the app.
   The first successful Microsoft login creates that account's database row; the configured admin UPN is assigned the `admin` role there.
   The dashboard displays the signed-in email and role. The “Quản trị đề” link appears only when that email matches `ADMIN_UPN` (case-insensitive). If they differ, set `ADMIN_UPN` in `.env` to the exact email shown, restart the app, then sign out and sign in again.
   The signed-in navigation includes **Tài khoản của tôi** for the current user's own profile and progress.
   For a production deployment behind an HTTPS reverse proxy, set `PUBLIC_BASE_URL` to the public HTTPS origin and `SESSION_COOKIE_SECURE=true`, then serve `app:app` with Waitress rather than `app.py`'s development server.

   Production WSGI launch command (behind a TLS-terminating reverse proxy):

   ```powershell
   .\venv\Scripts\waitress-serve.exe --listen=127.0.0.1:5000 app:app
   ```

## Question bank JSON

Administrators can upload a JSON file from **Quản trị đề**. The top-level `id` is a lowercase course key; `correct` contains zero-based choice indexes. Existing attempts retain the question snapshot they started with.
The [SC-300 sample bank](./data/sc-300-sample.json) is a short, original practice set for testing upload and multi-answer behavior; it is not an official exam bank. In full practice mode, submit each question for immediate feedback. Mock exams do not reveal correctness or explanations until the whole attempt is submitted.
The original MS-102 question bank is excluded from version control. Only upload or distribute question content you have permission to use.

```json
{
  "id": "sc-300",
  "title": "Luyện thi SC-300",
  "questions": [
    {
      "id": "identity-q001",
      "domain": "Microsoft Entra ID",
      "question": "Which option is correct?",
      "choices": ["Option A", "Option B", "Option C"],
      "correct": [1],
      "explanation": "Option B is correct because ..."
    }
  ]
}
```

## Security notes

- The authorization code flow uses MSAL's saved flow state validation. Flask forms and JSON mutations also require a CSRF token.
- Flask uses signed opaque cookies backed by server-side session storage, with `HttpOnly`, `SameSite=Lax`, and session-ID rotation after sign-in. Access and refresh tokens are not stored in the cookie. The MSAL cache is encrypted before it is stored in MySQL and is deleted on logout.
- Sign-in is restricted to the configured tenant. Admin authorization is checked against the database on each admin request.
- The organization directory is synchronized from Microsoft Graph every 15 minutes using delegated `User.ReadBasic.All`; it stores only object ID, display name, email/UPN, and sync status. The progress page shows directory users with zero activity as “Chưa làm”. If Graph is unavailable, the page marks the cached directory as stale instead of silently presenting it as current.
- Use a dedicated database account, a random secret, HTTPS, and `SESSION_COOKIE_SECURE=true` outside localhost. Keep the application behind a production WSGI server and TLS reverse proxy; Flask's built-in server is for local development only.
- Members of the configured tenant can see each other's course names, completion counts, best scores, and latest completion time. They cannot see answer selections or explanations from other users' attempts.
- Administrators can open a directory member's profile to view basic directory/account information, course progress, and recent attempt summaries. Answer selections and explanations are never included in these profiles.

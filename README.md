# HU CS & IT Knowledge Engine — Flask

## Setup

1. Clone this repo and `cd` into it.

2. Create your `.env` file from the template and fill in your own values:
   ```
   cp .env.example .env
   ```
   Then edit `.env`:
   ```
   GEMINI_API_KEY=your_key_here
   SECRET_KEY=any_random_string_here
   ```
   Get a Gemini API key at https://aistudio.google.com/apikey. Never commit your real `.env`.

3. Install dependencies (in your venv):
   ```
   pip install -r requirements.txt
   ```

4. `users.json` is git-ignored and auto-created on first run with default `student`/`admin` accounts (see below). If you want to seed it yourself, copy `users.json.example` to `users.json` and edit it.

5. Delete old `chroma_db` folder if migrating from Streamlit.

6. Run:
   - Windows: double-click `run.bat`
   - Manual: `python app.py`

7. Open browser: http://localhost:5000

## Default login (auto-created on first run)
- Username: `student` | Password: `hu2026`
- Username: `admin`   | Password: `admin123`

**Change these default passwords before deploying anywhere beyond local testing.**

## Production deployment (Linux/server)
```
gunicorn -w 2 -b 0.0.0.0:5000 app:app
```

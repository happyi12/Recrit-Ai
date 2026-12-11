# AI Smart Recruitment System — Flask Edition

An end-to-end AI-powered recruitment platform: resume parsing, Sentence-BERT
semantic skill matching, ATS scoring, skill-gap analysis, candidate ranking,
AI resume summaries, AI-generated HR/technical interview questions, a
browser-based voice mock interview, a recruiter analytics dashboard,
email + calendar interview scheduling, and PDF performance reports.
Separate HR/Admin and candidate portals provide vacancy management,
candidate accounts, profile updates, application tracking and notifications.
Admin-created line-manager accounts can review only vacancies HR assigns to
them, see applicant score explanations and CVs, and record interview feedback.

## 1. Setup

```bash
python3 -m venv venv
source venv/bin/activate          # Windows: venv\Scripts\activate

pip install -r requirements.txt
```

First run will download the Sentence-BERT model (`all-MiniLM-L6-v2`, ~90MB)
from Hugging Face — make sure you have internet access the first time. If it
can't reach the internet, the app automatically falls back to TF-IDF
similarity so it still runs (see `utils/matcher.py`).

## 2. Run

```bash
python3 app.py
```

Visit **http://localhost:5000**. A SQLite database is created automatically
at `instance/recruitment.db` on first run.

Local environment settings can be placed in the root `.env` file (ignored by
Git). Set `DATABASE_URL` there to use Supabase PostgreSQL; see
`database/README.md` for Supabase setup and SQLite migration instructions.

## 3. Walkthrough

1. Go to **Post a Job** → sign up as HR → create a job. Required skills are
   auto-detected from the description.
2. Visit `/jobs`, create a candidate account or log in, then apply with a
   resume (PDF/DOCX/TXT). The candidate dashboard tracks application and
   interview status.
3. The candidate is redirected to a **Results** page with their ATS score,
   sub-score breakdown, skill-gap analysis, and an AI resume summary.
4. From there they can take a **Voice Mock Interview** (uses the browser's
   Web Speech API — Chrome/Edge recommended) which scores each spoken
   answer's relevance.
5. Back on the HR side, the **Job Detail** page shows every candidate
   ranked by ATS score, with charts, status management, interview
   scheduling (sends an email if SMTP env vars are set, and always
   generates a downloadable `.ics` calendar invite), and one-click PDF
   report downloads.

HR can assign a line manager when posting or editing a vacancy. A system
administrator creates manager accounts from the admin dashboard; HR can assign
managers whose company matches the vacancy owner's company. Managers sign in
through **Manager Portal** and only see their assigned vacancies.

From the HR dashboard, HR can delete a vacancy with no applicants. Published
vacancies that already have applicants can be cancelled to stop new applications;
the vacancy and existing applications remain available as historical records.

The admin portal also provides global account and vacancy management, searchable
application review, system analytics, and paginated audit/status history. Admins
can create and update HR and candidate accounts, deactivate or reactivate
accounts without deleting their associated records, and edit job details and
publication status. Application status overrides require a reason, notify the
candidate, and are attributed to the administrator in both status history and
audit logs. Administrator overrides can select candidates even when the
vacancy's stated position count has been reached.

New applications require a date of birth and CV, and accept a separate
application letter and multiple transcript/certificate files. After applying,
each candidate must complete a five-question oral test before viewing results.
Its mark out of 50 is an automated transcript-relevance proxy; it does not
assess voice quality and is not included in ATS scoring or ranking. HR can
review candidate responses and download a vacancy-specific Excel performance
sheet. Date of birth is included in that HR-only export as requested.

Applicants may optionally provide self-described gender groups
for an aggregate fairness review. These values are excluded from ATS scoring
and ranking. Ethnicity reporting has been removed, and previously stored
ethnicity values are cleared when the app starts. HR can review metrics only
for its own vacancies; system
administrators can review all vacancies. Groups with fewer than five
applications are suppressed. The report is a diagnostic aid, not a legal
compliance determination or an automated hiring decision.

Pre-existing applications from the anonymous version remain available to HR,
but are not automatically claimed by a new account based only on an email
address. Candidate account recovery links require SMTP configuration.

## 4. Optional: real LLM-generated questions/summaries

By default, interview questions come from a curated template bank and
resume summaries use an offline Sentence-BERT centrality method — so the
app works with **zero API keys**. To plug in a real LLM (OpenAI or Groq):

```bash
export LLM_PROVIDER=openai
export OPENAI_API_KEY=sk-...
pip install openai
```

or

```bash
export LLM_PROVIDER=groq
export GROQ_API_KEY=gsk-...
pip install groq
```

See `utils/llm.py`.

Candidate ranking uses base weights of qualification-context similarity (40%),
required skill overlap (40%) and experience fit (20%), normalized over the
criteria specified for each job. The semantic comparison uses
structured job-related fields rather than raw CV text; AI rankings assist HR
and do not make hiring decisions. Scores saved by earlier versions remain
visible to HR as legacy scores but are excluded from current rankings because
their scoring basis differs.

## 5. Optional: email sending

Interview scheduling always produces a downloadable `.ics` calendar file.
Candidate password-reset links and interview notifications are emailed when
SMTP is configured:

```bash
export SMTP_HOST=smtp.gmail.com
export SMTP_PORT=587
export SMTP_USER=you@gmail.com
export SMTP_PASSWORD=your-app-password
```

Admin password recovery also requires `ADMIN_EMAIL` to be set to the
administrator's recovery address. The app associates it with the configured
`ADMIN_USERNAME` (default: `admin`). Set a stable `SECRET_KEY` so reset links
remain valid across restarts. Reset links expire after one hour and are
single-use.

For local development without SMTP, set `ADMIN_LOCAL_PASSWORD_RESET=1` to
show a local reset-link generator and one-time credential replacement flow on
the admin pages. Both are restricted to loopback requests and disabled on
Render. The **Create account** button replaces the configured admin's
credentials once; it is not public admin registration. Do not enable this
option in production.

Without SMTP configuration, interview invites remain available as `.ics`
files, but password-reset links cannot be delivered by email. For HTTPS
deployments, set `SESSION_COOKIE_SECURE=1`.

## 6. Project structure

```
app.py                  Flask routes (all endpoints)
database.py              SQLAlchemy models for HR, candidate accounts, jobs, applications and audit history
utils/
  skills_data.py          Skill taxonomy used for parsing, matching, questions
  parser.py               Resume text extraction + info extraction (PyMuPDF)
  matcher.py               Sentence-BERT semantic matching + ATS scoring
  summarizer.py            Embedding-centrality AI resume summary
  questions.py              HR + technical interview question generation
  llm.py                    Optional hosted-LLM hook (OpenAI/Groq)
  pdf_report.py             ReportLab PDF report generator
  scheduler.py              .ics calendar invite + SMTP email
database/
  schema.sql                 Alternate Supabase-Auth schema (not used by Flask)
  indexes.sql                Indexes for that alternate schema
  rls_policies.sql           RLS for that alternate Supabase-Auth schema
  README.md                  Flask PostgreSQL connection and data copy steps
templates/                Jinja2 HTML (dark "neural network" themed UI)
static/css/style.css       Design tokens, animations, glassmorphism
static/js/main.js           Node-network canvas, score rings, dropzone, mic UI
```

## 7. Deploying to Render

This repo is already set up for Render — it includes a `Procfile`,
`render.yaml`, and a configurable `DATA_DIR` for database/uploads. The
included Blueprint uses Render's free plan and temporary storage.

**Option A — Blueprint (recommended, one click):**
1. Push this folder to a GitHub repo.
2. In Render: **New → Blueprint**, point it at the repo. Render reads
   `render.yaml` and sets up the free web service, build/start commands,
   generated `SECRET_KEY` and `ADMIN_PASSWORD`, and temporary storage at
   `/tmp/recruitment-data`.
3. Click **Apply**. First deploy takes a few minutes (installing
   `torch`/`sentence-transformers` and pre-downloading the BERT model
   during the build step, so runtime startup is fast). Free services may
   sleep when idle, and their limited memory may not be enough for the AI
   models. Data in temporary storage is lost on restart or redeploy.

**Option B — Manual web service:**
1. **New → Web Service**, connect the repo.
2. **Build Command:**
   ```
   pip install -r requirements.txt && python3 -c "from sentence_transformers import SentenceTransformer; SentenceTransformer('all-MiniLM-L6-v2')"
   ```
   (the second part pre-caches the model during build, not at runtime)
3. **Start Command:**
   ```
   gunicorn app:app --bind 0.0.0.0:$PORT --workers 1 --threads 4 --timeout 300
   ```
4. Add environment variables: `SECRET_KEY` (any long random string),
   `DATA_DIR=/tmp/recruitment-data` for temporary storage, or a persistent
   disk path if you choose a paid plan.
5. The free plan has limited memory and temporary storage; it may sleep
   when idle, and the AI models may exceed its memory. A paid plan and
   persistent disk are needed for more memory and data persistence.

**Notes:**
- `--workers 1` is intentional: each gunicorn worker loads its own copy
  of the BERT model, so more workers = more memory, not more speed for
  this workload. `--threads 4` gives you concurrency without that cost.
- SQLite remains the local default. To use Supabase or another PostgreSQL
  database, set the `DATABASE_URL` environment variable. To copy an existing
  SQLite database, see `database/README.md` and run
  `migrate_sqlite_to_postgres.py` against an empty PostgreSQL database.
- A persistent disk is needed if uploaded CVs and generated reports must
  survive restarts; moving the database to PostgreSQL does not move those files.
- New HR passwords are stored as Werkzeug password hashes. Existing plaintext
  passwords are upgraded to hashes after a successful login. Use strong,
  unique passwords and a production `SECRET_KEY`.

`database/README.md` documents the Flask PostgreSQL connection and SQLite data
copy. The SQL files in `database/` describe a separate Supabase-Auth schema and
are not used by the current Flask application.

Resume files remain in the protected `uploads/` storage directory; the database
stores resume references, extracted candidate information, scores, interview
records, manager assignments and optional fairness disclosures.

Deploying elsewhere (Railway, PythonAnywhere, AWS Elastic Beanstalk,
your own server behind nginx) works the same way — it's a standard
Flask + gunicorn app. Just set `SECRET_KEY` and, if you want
persistence, `DATA_DIR` to point at a writable, persistent path.

## 8. Training / exploring the DL pipeline in Colab

See `AI_Smart_Recruitment_Colab.ipynb` — it walks through resume parsing,
Sentence-BERT embeddings, ATS scoring and skill-gap analysis on sample data,
so you can experiment with the model before/alongside the Flask app.

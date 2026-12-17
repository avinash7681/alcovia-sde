# Alcovia Tool Service

Privacy-enforcing HTTP tool layer for the Alcovia SDE intern take-home.

## Run

```bash
python -m venv .venv
# Windows: .venv\\Scripts\\activate
# macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
uvicorn main:app --reload
```

Service: `http://127.0.0.1:8000`; interactive API docs: `/docs`.

## Tools

`POST /tools/{tool_name}` exposes `list_students`, `get_roadmap`, `list_sessions`, `get_progress`, `search_faqs`, `reschedule_session`, `escalate_to_coach`, and `log_feedback`. `GET /tools` returns model-readable descriptions and JSON argument schemas. `POST /reset` restores the original dataset and clears generated action records.

## Data findings and decisions

The supplied data has 15 students, 15 parents, 3 coaches, 14 roadmaps, 69 sessions, 57 progress entries and 24 FAQs. One student name has a leading space and lowercase initial; name search normalizes case and trims the query. There are duplicate FAQ questions with conflicting policy text (including rescheduling and refunds); the service returns matched source entries rather than silently choosing a policy. The supplied `meta.json` timestamp is the sole clock for filtering and action timestamps.

Privacy is enforced on every student-specific operation: teens access only themselves, parents only linked students, and coaches only assigned students. Session output deliberately excludes `internal_note` (which contains sensitive content and an instruction-like string); only `summary_for_family` is returned. Internal FAQs are coach-only. Actions are written to `actions_log.jsonl`; task and feedback payloads are separately persisted in `tasks.jsonl` and `feedback.jsonl`. Rescheduling requires a scheduled future session, at least 24 hours' notice, a future timezone-aware target and no time collision. A monthly cap of two moves is applied, following the stricter source FAQ because two published FAQs conflict. `/reset` restores the supplied session data and removes generated action files.

The dataset itself is retained under `data/` unchanged on first run; reschedules are persisted to `data/sessions.json` and reset restores the original in-memory snapshot.

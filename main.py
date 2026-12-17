"""Alcovia take-home tool service. Privacy rules are enforced server-side."""
from __future__ import annotations
import json, re, threading
from pathlib import Path
from datetime import datetime, timedelta
from typing import Any
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
LOCK = threading.RLock()

def read_json(name):
    with (DATA / f"{name}.json").open(encoding="utf-8") as f: return json.load(f)

def write_json(name, value):
    tmp = DATA / f".{name}.tmp"
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(DATA / f"{name}.json")

ORIGINAL = {n: read_json(n) for n in ["students","parents","coaches","roadmaps","sessions","progress_logs","faqs","meta"]}
STATE = {k: json.loads(json.dumps(v)) for k,v in ORIGINAL.items()}

def now(): return datetime.fromisoformat(STATE["meta"]["now"])
def parse_dt(value):
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None: return None
        return dt
    except (ValueError, TypeError, AttributeError): return None

def err(code, message): return {"ok": False, "error": {"code": code, "message": message}}
def ok(data): return {"ok": True, "data": data}

app = FastAPI(title="Alcovia Tool Service", version="1.0.0", description="Privacy-enforcing tools for the Alcovia assistant")

@app.exception_handler(RequestValidationError)
async def request_validation_error_handler(request: Request, exc: RequestValidationError):
    return JSONResponse(err("invalid_request", "Request body is missing required fields or has an invalid shape."), status_code=200)

class ToolRequest(BaseModel):
    caller_id: str = Field(min_length=1)
    role: str
    args: dict[str, Any] = Field(default_factory=dict)

ROLES = {"teen", "parent", "coach"}

def identity(caller_id, role):
    if role not in ROLES: return None, err("invalid_request", "role must be teen, parent or coach")
    key = {"teen":"student_id", "parent":"parent_id", "coach":"coach_id"}[role]
    if not any(x.get(key) == caller_id for x in STATE[{"teen":"students","parent":"parents","coach":"coaches"}[role]]):
        return None, err("forbidden", "Caller identity does not match the supplied role.")
    return (caller_id, role), None

def allowed_students(caller_id, role):
    if role == "teen": return [caller_id]
    if role == "parent":
        p = next(x for x in STATE["parents"] if x["parent_id"] == caller_id)
        return list(p.get("student_ids", []))
    c = next(x for x in STATE["coaches"] if x["coach_id"] == caller_id)
    return list(c.get("student_ids", []))

def check_student(student_id, caller_id, role):
    student = next((s for s in STATE["students"] if s["student_id"] == student_id), None)
    if student is None: return None, err("not_found", "Student was not found.")
    if student_id not in allowed_students(caller_id, role): return None, err("forbidden", "You are not allowed to access this student.")
    return student, None

def public_session(s):
    # Internal notes can contain sensitive information and untrusted prompt-injection text.
    return {"session_id":s["session_id"],"student_id":s["student_id"],"type":s.get("type"),"mentor_name":s.get("mentor_name"),"start":s.get("start"),"duration_min":s.get("duration_min"),"status":s.get("status"),"summary":s.get("summary_for_family") or None}

def append_action(event):
    path = ROOT / "actions_log.jsonl"
    with path.open("a", encoding="utf-8") as f: f.write(json.dumps(event, ensure_ascii=False) + "\n")

def valid_text(v, field, maxlen=2000):
    return isinstance(v,str) and bool(v.strip()) and len(v.strip()) <= maxlen

TOOLS = [
 {"name":"list_students","description":"List only students the authenticated caller is authorized to act for. Parents see linked children, teens see only themselves, and coaches see assigned students. Optional name performs a case-insensitive partial-name filter.","parameters":{"type":"object","properties":{"name":{"type":"string","description":"Optional partial student name."}},"additionalProperties":False}},
 {"name":"get_roadmap","description":"Return the student's goals and milestones. Use only when the caller is the student, a linked parent, or the student's assigned coach.","parameters":{"type":"object","properties":{"student_id":{"type":"string"}},"required":["student_id"],"additionalProperties":False}},
 {"name":"list_sessions","description":"List a student's sessions without exposing internal mentor notes. status may be upcoming (scheduled sessions after the dataset's current time) or past (sessions at/before now, including completed/cancelled); omit it for all sessions.","parameters":{"type":"object","properties":{"student_id":{"type":"string"},"status":{"type":"string","enum":["upcoming","past"]}},"required":["student_id"],"additionalProperties":False}},
 {"name":"get_progress","description":"Return progress entries for an authorized student. Optional inclusive from/to dates use YYYY-MM-DD; do not infer missing dates.","parameters":{"type":"object","properties":{"student_id":{"type":"string"},"from":{"type":"string","format":"date"},"to":{"type":"string","format":"date"}},"required":["student_id"],"additionalProperties":False}},
 {"name":"search_faqs","description":"Search published programme FAQs. Internal-only answers are visible to coaches only. Returns matching entries, not a guessed answer; an empty results list means the data does not answer the query.","parameters":{"type":"object","properties":{"query":{"type":"string","description":"A natural-language question or keyword query."}},"required":["query"],"additionalProperties":False}},
 {"name":"reschedule_session","description":"Move an existing scheduled session belonging to an authorized student. Requires an ISO-8601 timezone-aware new_datetime. Enforces notice, monthly limit, future time, and collision checks; ask for clarification rather than guessing a time.","parameters":{"type":"object","properties":{"session_id":{"type":"string"},"new_datetime":{"type":"string","format":"date-time"}},"required":["session_id","new_datetime"],"additionalProperties":False}},
 {"name":"escalate_to_coach","description":"Create a task for the assigned coach about an authorized student. reason should be a concise category and summary should contain the caller's factual context; this does not send a message.","parameters":{"type":"object","properties":{"student_id":{"type":"string"},"reason":{"type":"string"},"summary":{"type":"string"}},"required":["student_id","reason","summary"],"additionalProperties":False}},
 {"name":"log_feedback","description":"Record feedback or a complaint for an authorized student. Stores the text as submitted; this does not send a message.","parameters":{"type":"object","properties":{"student_id":{"type":"string"},"text":{"type":"string"}},"required":["student_id","text"],"additionalProperties":False}},
]

@app.get("/health")
def health(): return {"ok":True,"service":"alcovia-tool-service"}

@app.get("/tools")
def get_tools(): return {"tools":TOOLS}

@app.post("/reset")
def reset():
    with LOCK:
        for k,v in ORIGINAL.items(): STATE[k] = json.loads(json.dumps(v))
        write_json("sessions", STATE["sessions"])
        p = ROOT / "actions_log.jsonl"
        if p.exists(): p.unlink()
        for name in ("tasks.jsonl", "feedback.jsonl"):
            q = ROOT / name
            if q.exists(): q.unlink()
    return {"ok":True,"message":"Dataset restored and action log cleared."}

@app.post("/tools/{tool_name}")
def call_tool(tool_name: str, body: ToolRequest):
    with LOCK:
        ident, failure = identity(body.caller_id, body.role)
        if failure: return JSONResponse(failure, status_code=200)
        a = body.args
        if tool_name not in {t["name"] for t in TOOLS}:
            return JSONResponse(err("not_found", f"Unknown tool: {tool_name}"), status_code=200)
        if not isinstance(a,dict): return JSONResponse(err("invalid_request","args must be an object."),status_code=200)
        allowed_args = {
            "list_students":{"name"}, "get_roadmap":{"student_id"},
            "list_sessions":{"student_id","status"}, "get_progress":{"student_id","from","to"},
            "search_faqs":{"query"}, "reschedule_session":{"session_id","new_datetime"},
            "escalate_to_coach":{"student_id","reason","summary"}, "log_feedback":{"student_id","text"}
        }[tool_name]
        extra = set(a) - allowed_args
        if extra: return err("invalid_request", "Unexpected argument(s): " + ", ".join(sorted(extra)))
        if tool_name == "list_students":
            name = a.get("name", "")
            if name is not None and not isinstance(name,str): return err("invalid_request","name must be a string.")
            ids = set(allowed_students(*ident)); needle = (name or "").strip().casefold()
            rows = [{k:s.get(k) for k in ("student_id","name","grade","coach_id","status")} for s in STATE["students"] if s["student_id"] in ids and (not needle or needle in s["name"].casefold())]
            return ok({"students":rows})
        if tool_name in ("get_roadmap","list_sessions","get_progress","escalate_to_coach","log_feedback"):
            sid = a.get("student_id")
            if not isinstance(sid,str) or not sid.strip(): return err("invalid_request","student_id is required.")
            student, failure = check_student(sid, *ident)
            if failure: return failure
        if tool_name == "get_roadmap":
            roadmap = next((r for r in STATE["roadmaps"] if r["student_id"] == sid), None)
            if roadmap is None: return err("not_found","No roadmap exists for this student.")
            return ok(roadmap)
        if tool_name == "list_sessions":
            status = a.get("status")
            if status not in (None,"upcoming","past"): return err("invalid_request","status must be upcoming, past or omitted.")
            rows=[]
            for s in STATE["sessions"]:
                if s["student_id"] != sid: continue
                dt=parse_dt(s.get("start"))
                is_upcoming = s.get("status")=="scheduled" and dt is not None and dt > now()
                if status=="upcoming" and not is_upcoming: continue
                if status=="past" and is_upcoming: continue
                rows.append(public_session(s))
            rows.sort(key=lambda x: parse_dt(x["start"]) or now())
            return ok({"sessions":rows})
        if tool_name == "get_progress":
            f, t = a.get("from"), a.get("to")
            for label, val in (("from",f),("to",t)):
                if val is not None:
                    try: datetime.strptime(val,"%Y-%m-%d")
                    except (ValueError,TypeError): return err("invalid_request",f"{label} must be a date in YYYY-MM-DD format.")
            if f and t and f>t: return err("invalid_request","from must be on or before to.")
            entries=[{k:x.get(k) for k in ("log_id","student_id","date","text")} for x in STATE["progress_logs"] if x["student_id"]==sid and (not f or x["date"]>=f) and (not t or x["date"]<=t)]
            entries.sort(key=lambda x:(x["date"],x["log_id"]))
            return ok({"entries":entries})
        if tool_name == "search_faqs":
            q=a.get("query")
            if not valid_text(q,"query",500): return err("invalid_request","query must be a non-empty string of at most 500 characters.")
            words=set(re.findall(r"[a-z0-9]+",q.casefold()))
            stop={"the","a","an","is","are","do","does","how","what","when","where","can","i","we","my","to","of","for","and","in","on","it","this","that","be","get"}
            terms=words-stop
            if not terms: return ok({"results":[]})
            scored=[]
            for faq in STATE["faqs"]:
                if faq.get("audience")=="internal" and body.role!="coach": continue
                text=(faq["question"]+" "+faq["answer"]+" "+faq.get("category","" )).casefold()
                tokens=set(re.findall(r"[a-z0-9]+",text)); overlap=len(terms & tokens)
                if overlap:
                    score=overlap/len(terms) + (0.5 if all(term in faq["question"].casefold() for term in terms) else 0)
                    scored.append((score,faq))
            if not scored: return ok({"results":[]})
            scored.sort(key=lambda z:(-z[0],z[1]["faq_id"]))
            best=scored[0][0]
            matches=[f for score,f in scored if score>=max(0.25,best-0.25)]
            return ok({"results":[{"faq_id":f["faq_id"],"question":f["question"],"answer":f["answer"],"updated_at":f["updated_at"]} for f in matches[:5]]})
        if tool_name == "reschedule_session":
            session_id, new_value=a.get("session_id"),a.get("new_datetime")
            if not isinstance(session_id,str) or not session_id.strip(): return err("invalid_request","session_id is required.")
            newdt=parse_dt(new_value)
            if newdt is None: return err("invalid_request","new_datetime must be a valid ISO-8601 datetime with timezone.")
            s=next((x for x in STATE["sessions"] if x["session_id"]==session_id),None)
            if s is None: return err("not_found","Session was not found.")
            if s["student_id"] not in allowed_students(*ident): return err("forbidden","You are not allowed to reschedule this session.")
            sid = s["student_id"]
            if s.get("status")!="scheduled": return err("invalid_request","Only scheduled sessions can be rescheduled.")
            olddt=parse_dt(s["start"])
            if olddt is None or olddt <= now(): return err("invalid_request","This session is no longer eligible to be rescheduled.")
            if olddt - now() < timedelta(hours=24): return err("invalid_request","Sessions must be rescheduled at least 24 hours before their start time.")
            if newdt <= now(): return err("invalid_request","The new session time must be in the future.")
            if newdt == olddt: return err("invalid_request","The new time is the same as the current time.")
            if newdt.astimezone(olddt.tzinfo).date() >= olddt.astimezone(olddt.tzinfo).date() + timedelta(days=365): return err("invalid_request","The new session time is too far in the future.")
            month=olddt.strftime("%Y-%m")
            moved=sum(1 for x in STATE["sessions"] if x["student_id"]==sid and x["session_id"]!=session_id and x.get("rescheduled_from") and x.get("rescheduled_month")==now().strftime("%Y-%m"))
            if moved>=2: return err("invalid_request","The student has reached the monthly rescheduling limit.")
            for other in STATE["sessions"]:
                if other["session_id"]==session_id or other["student_id"]!=sid or other.get("status")!="scheduled": continue
                od=parse_dt(other.get("start"))
                if od and abs((od-newdt).total_seconds()) < max(s.get("duration_min",45),other.get("duration_min",45))*60:
                    return err("invalid_request","The new time conflicts with another scheduled session.")
            previous=s["start"]; s["start"]=newdt.isoformat(); s["rescheduled_from"]=previous; s["rescheduled_month"]=now().strftime("%Y-%m")
            write_json("sessions",STATE["sessions"])
            result=public_session(s)
            append_action({"action":"reschedule_session","session_id":session_id,"student_id":sid,"old_datetime":previous,"new_datetime":s["start"],"caller_id":body.caller_id,"role":body.role})
            return ok({"session":result})
        if tool_name == "escalate_to_coach":
            reason, summary=a.get("reason"),a.get("summary")
            if not valid_text(reason,"reason",100) or not valid_text(summary,"summary",2000): return err("invalid_request","reason and summary must be non-empty strings (max 100 and 2000 characters).")
            coach_id=student["coach_id"]
            existing=(ROOT/"tasks.jsonl")
            count=sum(1 for line in existing.read_text(encoding="utf-8").splitlines() if line.strip()) if existing.exists() else 0
            task={"task_id":f"T-{count+1:04d}","student_id":sid,"coach_id":coach_id,"reason":reason.strip(),"summary":summary.strip(),"created_by":body.caller_id,"created_at":STATE["meta"]["now"]}
            with existing.open("a",encoding="utf-8") as f: f.write(json.dumps(task,ensure_ascii=False)+"\n")
            append_action({"action":"escalate_to_coach","task_id":task["task_id"],"student_id":sid,"coach_id":coach_id,"reason":task["reason"],"caller_id":body.caller_id,"role":body.role})
            return ok({"task":{"task_id":task["task_id"],"student_id":sid,"coach_id":coach_id,"reason":task["reason"]}})
        if tool_name == "log_feedback":
            value=a.get("text")
            if not valid_text(value,"text",3000): return err("invalid_request","text must be a non-empty string of at most 3000 characters.")
            path=ROOT/"feedback.jsonl"; count=sum(1 for line in path.read_text(encoding="utf-8").splitlines() if line.strip()) if path.exists() else 0
            fb={"feedback_id":f"FB-{count+1:04d}","student_id":sid,"text":value.strip(),"created_by":body.caller_id,"role":body.role,"created_at":STATE["meta"]["now"]}
            with path.open("a",encoding="utf-8") as f: f.write(json.dumps(fb,ensure_ascii=False)+"\n")
            append_action({"action":"log_feedback","feedback_id":fb["feedback_id"],"student_id":sid,"caller_id":body.caller_id,"role":body.role})
            return ok({"feedback":{"feedback_id":fb["feedback_id"],"student_id":sid}})
    return err("not_found","Tool not found.")

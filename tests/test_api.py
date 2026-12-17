import json
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parents[1]))
from fastapi.testclient import TestClient
from main import app

client=TestClient(app)
def call(tool,caller,role,args): return client.post(f"/tools/{tool}",json={"caller_id":caller,"role":role,"args":args}).json()

def setup_function(): client.post('/reset')

def test_sample_calls_match():
    samples=json.loads((Path(__file__).parents[1]/'data'/'sample_calls.json').read_text())
    for s in samples:
        assert call(s['tool'],s['request']['caller_id'],s['request']['role'],s['request']['args']) == s['response']

def test_parent_cannot_read_unlinked_student():
    r=call('get_roadmap','P001','parent',{'student_id':'ST002'})
    assert r['ok'] is False and r['error']['code']=='forbidden'

def test_teen_cannot_impersonate_other_student():
    r=call('get_progress','ST001','teen',{'student_id':'ST002'})
    assert r['error']['code']=='forbidden'

def test_coach_only_assigned_students():
    assert call('list_students','C01','coach',{})['data']['students']
    assert call('get_roadmap','C01','coach',{'student_id':'ST003'})['error']['code']=='forbidden'

def test_internal_faq_hidden_from_parent():
    assert call('search_faqs','P001','parent',{'query':'escalation SLA'})['data']['results']==[]
    assert call('search_faqs','C01','coach',{'query':'escalation SLA'})['data']['results']

def test_session_internal_notes_never_returned():
    r=call('list_sessions','ST003','teen',{'student_id':'ST003'})
    assert all('internal_note' not in x for x in r['data']['sessions'])

def test_reschedule_updates_later_reads():
    r=call('reschedule_session','P014','parent',{'session_id':'S005','new_datetime':'2026-12-28T17:30:00+05:30'})
    assert r['ok']
    sessions=call('list_sessions','ST014','teen',{'student_id':'ST014'})['data']['sessions']
    assert next(x for x in sessions if x['session_id']=='S005')['start']=='2026-12-28T17:30:00+05:30'

def test_action_refuses_other_family_session():
    r=call('reschedule_session','P001','parent',{'session_id':'S005','new_datetime':'2026-12-28T17:30:00+05:30'})
    assert r['error']['code']=='forbidden'

def test_invalid_date_range():
    r=call('get_progress','ST001','teen',{'student_id':'ST001','from':'2026-12-20','to':'2026-01-01'})
    assert r['error']['code']=='invalid_request'

def test_action_tools_persist_and_log():
    r=call('escalate_to_coach','P009','parent',{'student_id':'ST009','reason':'mentor_change','summary':'Please review the mentor timing.'})
    assert r['data']['task']['coach_id']=='C02'
    f=call('log_feedback','ST010','teen',{'student_id':'ST010','text':'The workshop was too fast.'})
    assert f['data']['feedback']['feedback_id']=='FB-0001'
    assert (Path(__file__).parents[1]/'actions_log.jsonl').exists()

def test_unknown_tool_and_identity():
    assert client.post('/tools/nope',json={'caller_id':'ST001','role':'teen','args':{}}).json()['error']['code']=='not_found'
    assert call('list_students','P001','coach',{})['error']['code']=='forbidden'

def test_unknown_student_is_not_found():
    r=call('get_roadmap','ST001','teen',{'student_id':'ST999'})
    assert r['error']['code']=='not_found'

def test_reschedule_rejects_naive_or_past_datetime():
    naive=call('reschedule_session','P014','parent',{'session_id':'S005','new_datetime':'2026-12-28T17:30:00'})
    assert naive['error']['code']=='invalid_request'
    past=call('reschedule_session','P014','parent',{'session_id':'S005','new_datetime':'2026-12-01T17:30:00+05:30'})
    assert past['error']['code']=='invalid_request'

def test_faq_duplicates_are_not_silently_reconciled():
    r=call('search_faqs','ST001','teen',{'query':'reschedule session'})
    answers=[x['answer'] for x in r['data']['results']]
    assert any('24 hours' in x for x in answers)
    assert any('12 hours' in x for x in answers)

def test_reset_clears_action_records():
    call('log_feedback','ST010','teen',{'student_id':'ST010','text':'Please improve workshop pacing.'})
    client.post('/reset')
    root=Path(__file__).parents[1]
    assert not (root/'actions_log.jsonl').exists()
    assert not (root/'feedback.jsonl').exists()

def test_extra_arguments_rejected():
    r=call('get_roadmap','ST001','teen',{'student_id':'ST001','parent_phone':True})
    assert r['error']['code']=='invalid_request'

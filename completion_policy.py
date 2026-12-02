"""Completion policy: evidence checks only, no connection or queue operations."""
import math
import re


def has_verified_terminal(job, device, tag, active=None):
    proof=job.get('terminal') or {}
    state=job.get('state')
    age=device.get('state_age_ms')
    if (device.get('online') is not True or type(age) not in (int,float)
            or not math.isfinite(age) or not 0<=age<=15000):
        return False
    if state not in ('completed','failed','cancelled') or proof.get('state')!=state:
        return False
    if (proof.get('source')!='printer_report' or proof.get('correlation')!='matched'
            or proof.get('quiescent') is not True):
        return False
    if (not isinstance(proof.get('observed_at'),str)
            or not re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z',proof['observed_at'])):
        return False
    generation=device.get('connection_generation')
    if not generation or proof.get('connection_generation')!=generation or device.get('standard_state')!='idle':
        return False
    if state=='completed' and (type(proof.get('error_code')) not in (int,float) or proof['error_code']!=0):
        return False
    live=device.get('standard_job_id')==job.get('job_id') and device['telemetry'].get('subtask_name')==tag
    status=device['telemetry'].get('gcode_state')
    observed=device.get('observed_job') or {}
    key=job.get('job_key')
    if key and observed.get('job_key') and key!=observed['job_key']:
        return False
    # A positive receipt arriving while the printer is still initially idle
    # can refer to the PREVIOUS plate. Require independently observed history
    # before accepting a jobless idle snapshot as this attempt's completion.
    monitor=(active or {}).get('local_monitor') or {}
    ended_to_idle=(status=='IDLE' and not device.get('standard_job_id')
        and monitor.get('seen_running') and monitor.get('terminal')==state
        and monitor.get('stage')=='terminal_observed' and key and key==monitor.get('job_key'))
    expected_status = 'FINISH' if state == 'completed' else 'FAILED'
    return bool(ended_to_idle or (live and status == expected_status))


def has_queue_owned_completion(active, device, observation, receipt, job, started_context):
    """Local FINISH policy, not a fabricated native quiescence certificate.

    The executor must also observe a stable interval before acting. A native
    negative/unknown terminal never falls back to this older-device path.
    """
    m=active.get('local_monitor') or {}
    observed=device.get('observed_job') or {}
    binding=active.get('standard_binding') or {}
    age=device.get('state_age_ms')
    context=(m.get('epoch'),m.get('generation'),m.get('job_key'))
    if (not observation or not started_context or tuple(started_context)!=context
            or observation.get('epoch')!=m.get('epoch')
            or observation.get('generation')!=m.get('generation')
            or observation.get('fresh') is not True or observation.get('history_complete') is not True
            or observation.get('device_state')!='idle'
            or m.get('stage')!='terminal_observed' or m.get('terminal')!='completed'
            or not m.get('seen_running') or not m.get('job_key')):
        return False
    if (device.get('online') is not True or type(age) not in (int,float)
            or not math.isfinite(age) or not 0<=age<=15000
            or device.get('standard_state')!='idle'
            or device.get('id')!=binding.get('device_id') or m.get('device_id')!=device.get('id')
            or device.get('connection_generation')!=m.get('generation')):
        return False
    for current in (observation.get('job') or {}, observed):
        if (current.get('state')!='completed' or current.get('job_key')!=m['job_key']
                or not active.get('tag') or current.get('task_tag')!=active['tag']):
            return False
    telemetry=device.get('telemetry') or {}
    if (telemetry.get('gcode_state')!='FINISH' or telemetry.get('subtask_name')!=active['tag']
            or telemetry.get('print_error') or telemetry.get('hms_count') or active.get('device_fault_wait')):
        return False
    if (receipt.get('state')!='succeeded' or receipt.get('dispatch')!='confirmed'
            or receipt.get('idempotency_key')!=active.get('request_id')
            or receipt.get('submission_scope')!=binding.get('submission_scope')
            or receipt.get('device_id')!=device['id'] or receipt.get('kind')!='print'):
        return False
    proof=job.get('terminal')
    if proof is not None:
        # An affirmative but incompletely bound native completion is advisory:
        # it neither authorizes this path nor vetoes our independent history.
        # Negative, unknown or malformed evidence remains blocking.
        if (not isinstance(proof,dict) or job.get('state')!='completed' or proof.get('state')!='completed'
                or proof.get('source')!='printer_report' or proof.get('correlation')!='matched'
                or proof.get('quiescent') is not True
                or type(proof.get('error_code')) not in (int,float) or proof['error_code']!=0
                or proof.get('connection_generation')!=device.get('connection_generation')
                or not isinstance(proof.get('observed_at'),str)
                or not re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z',proof['observed_at'])):
            return False
    elif job.get('state') not in ('pending','preparing','printing','paused'):
        return False
    if device.get('standard_job_id') not in ('',job.get('job_id')):
        return False
    return True

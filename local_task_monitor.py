"""Queue-owned observation of a submitted attempt; policy is separate.

Native job keys remain opaque. A locally observed terminal is distinct from
proof that end G-code has finished. This reducer performs no I/O.
"""
import copy
import math

def local_task_matches(active, device):
    """Fresh per-attempt observation for display/liveness, never control authority."""
    if not active or not active.get('standard_binding') or not device:return False
    m=active.get('local_monitor') or {};j=device.get('observed_job') or {}
    age=device.get('state_age_ms')
    return bool(device.get('online') is True and type(age) in (int,float)
        and math.isfinite(age) and 0 <= age <= 15000 and m.get('seen_running')
        and (m.get('stage') in ('printing','paused') or m.get('stage','').startswith('terminal_'))
        and m.get('device_id') == device.get('id')
        and m.get('generation') and m['generation'] == device.get('connection_generation')
        and m.get('job_key') and m['job_key'] == j.get('job_key')
        and active.get('tag') and active['tag'] == j.get('task_tag')
        and active['tag'] == device.get('telemetry',{}).get('subtask_name'))



def reduce_local_task(previous, observation, tag):
    scope = (observation['device_id'], observation['epoch'], observation['generation'])
    state = copy.deepcopy(previous) if previous else dict(
        device_id=scope[0], epoch=scope[1], generation=scope[2], gaps=observation['gaps'],
        cursor=0, job_key=None, seen_running=False, terminal=None, stage='awaiting_start',
        end_execution_verified=False)
    if state.get('stage') == 'review':
        return state
    if (state['device_id'],state['epoch'],state['generation']) != scope or state['gaps'] != observation['gaps']:
        state.update(stage='review', reason='observation_discontinuity', terminal=None)
        return state

    if previous and state['cursor'] < observation.get('history_floor',1)-1:
        state.update(stage='review',reason='history_evicted',terminal=None)
        return state

    def consume(job):
        if not job or state['stage']=='review':
            return
        status=job.get('state');key=job.get('job_key');name=job.get('task_tag')
        active=status in ('preparing','printing','paused')
        if name != tag or not key:
            if active and state['seen_running']:
                state.update(stage='review',reason='foreign_or_unidentified_job',terminal=None)
            return
        if state['job_key'] and key != state['job_key']:
            state.update(stage='review',reason='job_key_changed',terminal=None)
            return
        if state['terminal'] and (active or status in ('completed','failed','cancelled') and status!=state['terminal']):
            state.update(stage='review',reason='terminal_regression',terminal=None)
            return
        if status in ('printing','paused'):
            state.update(job_key=key,seen_running=True,stage=status,terminal=None)
        elif status=='preparing' and not state['seen_running']:
            state['stage']='preparing'
        elif status in ('completed','failed','cancelled') and state['seen_running']:
            state.update(terminal=status,stage='terminal_observed')

    for event in observation['events']:
        if event['sequence'] <= state['cursor']:
            continue
        state['cursor']=event['sequence']
        if event['generation'] != scope[2]:
            if not state['seen_running']:continue
            state.update(stage='review',reason='connection_changed',terminal=None)
            break
        if event.get('source')=='printer_report':
            consume(event.get('job'))
    state['cursor']=max(state['cursor'],observation['sequence'])
    if observation['fresh'] and observation.get('history_complete',True):
        consume(observation.get('job'))
        current=observation.get('job')
        if state['terminal'] and current and (current.get('task_tag')!=tag or current.get('job_key')!=state['job_key']):
            state.update(stage='review',reason='current_job_mismatch',terminal=None)
        elif state['terminal'] and observation['device_state']!='idle':
            state['stage']='terminal_waiting_idle'
        elif state['terminal']:
            state['stage']='terminal_observed'
    if not observation.get('history_complete',True) and state['stage']=='terminal_observed':
        state['stage']='terminal_waiting_history'
    # A disconnected/stale snapshot does not erase history or certify readiness.
    if not observation['fresh'] and state['stage']=='terminal_observed':
        state['stage']='terminal_waiting_snapshot'
    return state

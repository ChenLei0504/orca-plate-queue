"""Read-only consumer of Open Bamboo's versioned JSON C API.

Binds a module owned by Orca; never loads a networking library or sends commands.
This observation stream is deliberately NOT a task_monitor completion source.
"""
import copy
import ctypes
import json
import math
import re
import threading
import time
import uuid
from printer_models import canonical_model

READ_ONLY_NOTE = 'Open Bamboo 新接口已连接（只读）：可查看设备、温度和 AMS；任务发送与打印控制尚未开放。'

class QueueApiError(RuntimeError):
    def __init__(self, code, retryable=False):
        self.code, self.retryable = code, retryable
        super().__init__('Open Bamboo 接口暂不可用（' + code + '）。')


def _string(value, maximum=256, empty=False):
    if not isinstance(value, str) or len(value.encode('utf8')) > maximum or ('\0' in value) or (not value and not empty):
        raise ValueError('Open Bamboo 接口字符串无效。')
    return value


def _number(value, maximum=1e12):
    if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= maximum:
        raise ValueError('Open Bamboo 接口数值无效。')
    return value


def _unique_json(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Open Bamboo 接口包含重复字段。')
        result[key] = value
    return result


class OpenBambooReadOnly:
    owns_observation_client = True
    OPS = {'capabilities', 'client.open', 'client.close', 'devices.list', 'watch.set', 'snapshot.get', 'events.poll'}

    def __init__(self, dll, clock=time.monotonic):
        self.dll, self.clock = dll, clock
        self.call = dll.obn_queue_call_v1
        self.free = dll.obn_queue_free_v1
        self.call.argtypes = [ctypes.c_char_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_uint32)]
        self.call.restype = ctypes.c_int32
        self.free.argtypes = [ctypes.c_void_p]
        self.free.restype = None
        self.lock = threading.RLock()
        self.instance = self.epoch = self.revision = self.client = ''
        self.caps = {}
        self.cap_payload = {}
        self.watched = None
        self.cursor = None
        self.rows = {}
        self.events = []
        self.observation_epoch = uuid.uuid4().hex
        self.event_sequence = 0
        self.event_backlog = False
        self.gaps = 0
        self.next_poll = self.next_read = 0
        self.poll_interval = .5
        self.cached_at = self.clock()
        self.closed = False

    def _invalidate(self):
        self.observation_epoch = uuid.uuid4().hex
        self.watched = None
        self.cursor = None
        self.rows = {}
        self.events = []
        self.next_read = 0

    def _request(self, op, params=None):
        if self.closed:
            raise QueueApiError('client_closed')
        if op not in self.OPS:
            raise QueueApiError('not_supported')
        request = dict(api=1, request_id='read_'+uuid.uuid4().hex, op=op)
        if op not in ('capabilities', 'client.open'):
            request.update(client_id=self.client, session_epoch=self.epoch)
        if params is not None:
            request['params'] = params
        payload = json.dumps(request, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode('utf8')
        if len(payload) > 65536:
            raise ValueError('Open Bamboo 接口请求过大。')
        pointer, size = ctypes.c_void_p(), ctypes.c_uint32()
        try:
            rc = self.call(payload, len(payload), ctypes.byref(pointer), ctypes.byref(size))
            if rc != 0:
                raise QueueApiError('transport_error')
            if not pointer.value or not 0 < size.value <= 2097152:
                raise ValueError('Open Bamboo 接口响应大小无效。')
            raw = ctypes.string_at(pointer, size.value)
            if b'\0' in raw:
                raise ValueError('Open Bamboo 接口响应包含空字节。')
            result = json.loads(raw.decode('utf8'), object_pairs_hook=_unique_json,
                                parse_constant=lambda _: (_ for _ in ()).throw(ValueError('Non-finite JSON')))
        finally:
            if pointer.value:
                self.free(pointer)
        if not isinstance(result, dict) or type(result.get('api')) not in (int,float) or result['api'] != 1 or result.get('request_id') != request['request_id'] or result.get('op') != op or type(result.get('ok')) is not bool:
            raise ValueError('Open Bamboo 接口响应与请求不匹配。')
        meta = tuple(_string(result.get(k), 128) for k in ('instance_id', 'session_epoch', 'capabilities_revision'))
        changed = bool(self.instance) and meta != (self.instance, self.epoch, self.revision)
        if changed:
            if meta[0] != self.instance:
                self.client = ''
            self._invalidate()
            self.caps = {}
        self.instance, self.epoch, self.revision = meta
        if not result['ok']:
            error = result.get('error')
            if not isinstance(error, dict) or type(error.get('retryable')) is not bool:
                raise ValueError('Open Bamboo 接口错误格式无效。')
            code = _string(error.get('code'), 128)
            # Never surface arbitrary native error messages or account details.
            raise QueueApiError(code, error['retryable'])
        if not isinstance(result.get('result'), dict):
            raise ValueError('Open Bamboo 接口结果无效。')
        if changed and op not in ('capabilities', 'client.open', 'client.close'):
            raise QueueApiError('session_changed')
        return result['result']

    def capabilities(self):
        result = self._request('capabilities')
        operations = result.get('operations')
        if not isinstance(operations, list) or not all(isinstance(x, str) for x in operations) or not OpenBambooReadOnly.OPS.issubset(set(operations)) or 1 not in result.get('api_versions', []):
            raise QueueApiError('not_supported')
        if result.get('session_state') not in ('ready', 'signed_out', 'connecting', 'unavailable'):
            raise ValueError('Open Bamboo 会话状态无效。')
        limits = result.get('limits')
        if not isinstance(limits, dict):
            raise ValueError('Open Bamboo 接口能力无效。')
        max_devices = limits.get('max_devices_per_client')
        if type(max_devices) not in (int,float) or not 1 <= max_devices <= 1024 or int(max_devices) != max_devices:
            raise ValueError('Open Bamboo 设备容量无效。')
        self.poll_interval = max(.5, _number(limits.get('poll_min_interval_ms'), 60000)/1000)
        self.cap_payload = copy.deepcopy(result)
        self.caps = dict(session_state=result['session_state'], max_devices=min(int(max_devices),32))
        return copy.deepcopy(self.caps)

    def refresh(self):
        with self.lock:
            self.next_read = 0
        return 0

    def command(self, request):
        raise QueueApiError('read_only')

    def _printers(self, result, ids):
        rows = result.get('printers')
        if not isinstance(rows, list) or len(rows) != len(ids):
            raise ValueError('Open Bamboo 设备快照不完整。')
        checked = {}
        for row in rows:
            normalized = self._printer(row)
            identity = normalized['id']
            if identity not in ids or identity in checked:
                raise ValueError('Open Bamboo 设备快照身份不匹配。')
            checked[identity] = normalized
        cursor = _string(result.get('cursor'),128)
        self.rows, self.cached_at = checked, self.clock()
        return cursor

    @staticmethod
    def _printer(row):
        if not isinstance(row, dict):
            raise ValueError('Open Bamboo 设备快照无效。')
        identity = _string(row.get('device_id'),128)
        name = _string(row.get('name'),256,True) or identity
        model = _string(row.get('model'),256,True)
        generation = _string(row.get('connection_generation'),128)
        if type(row.get('online')) is not bool or row.get('state') not in ('idle','busy','offline','unknown'):
            raise ValueError('Open Bamboo 设备状态无效。')
        age = row.get('status_age_ms')
        age = 1e9 if age is None else _number(age)
        telemetry = {'gcode_state': 'IDLE' if row['state']=='idle' and row.get('job') is None else 'UNKNOWN'}
        job = row.get('job')
        if job is not None:
            if not isinstance(job, dict):
                raise ValueError('Open Bamboo 任务状态无效。')
            telemetry['gcode_state'] = dict(preparing='PREPARE',printing='RUNNING',paused='PAUSE',completed='FINISH',failed='FAILED',cancelled='FAILED').get(job.get('state'),'UNKNOWN')
            if job.get('progress_percent') is not None:
                telemetry['mc_percent'] = _number(job['progress_percent'],100)
            if job.get('task_tag') is not None:
                telemetry['subtask_name'] = _string(job['task_tag'],256,True)
            # Opaque job_key is not converted to task_id/subtask_id or an identity.
        temperature = row.get('temperature')
        if not isinstance(temperature, dict):
            raise ValueError('Open Bamboo 温度回报无效。')
        for source,target in [('nozzle_c','nozzle_temper'),('bed_c','bed_temper')]:
            value = temperature.get(source)
            if value is not None:
                telemetry[target] = _number(value,1000)
        slots = row.get('slots')
        if not isinstance(slots,list) or len(slots)>64:
            raise ValueError('Open Bamboo 耗材槽回报无效。')
        normalized, seen = [], set()
        for slot in slots:
            if not isinstance(slot,dict): raise ValueError('Open Bamboo 耗材槽无效。')
            sid = _string(slot.get('slot_id'),128)
            if sid in seen or slot.get('source') not in ('ams','external') or (slot.get('present') is not None and type(slot['present']) is not bool):
                raise ValueError('Open Bamboo 耗材槽身份无效。')
            seen.add(sid)
            color = slot.get('color')
            if color is not None and (not isinstance(color,str) or not re.fullmatch(r'#[0-9A-Fa-f]{6}(?:[0-9A-Fa-f]{2})?',color)):
                raise ValueError('Open Bamboo 耗材颜色无效。')
            match = re.fullmatch(r'ams-(\d{1,3})-slot-(\d{1,3})',sid)
            label = 'AMS '+str(int(match[1])+1)+' / '+str(int(match[2])+1) if match else '外挂耗材' if slot['source']=='external' else sid
            normalized.append(dict(id=sid,label=label,kind=slot['source'],present=slot.get('present'),type=_string(slot.get('type'),256,True),color=color or ''))
        return dict(id=identity,name=name,model=canonical_model(model) or model,online=row['online'],cloud_connected=False,
                    age_ms=age,state_age_ms=age,nozzle=None,slots=normalized,supported_options=[],telemetry=telemetry,
                    connection_generation=generation)

    @staticmethod
    def _observed_job(job):
        if job is None:return None
        if not isinstance(job,dict):raise ValueError('Open Bamboo 任务状态无效。')
        out={}
        for key,limit in (('job_key',128),('task_tag',256),('state',128)):
            value=job.get(key)
            out[key]=None if value is None else _string(value,limit,True)
        return out

    def _poll(self):
        if self.clock() < self.next_poll:
            return
        self.next_poll = self.clock()+self.poll_interval
        result = self._request('events.poll',dict(cursor=self.cursor,limit=256))
        events = result.get('events')
        if not isinstance(events,list) or len(events)>256 or type(result.get('has_more')) is not bool:
            raise ValueError('Open Bamboo 事件回报无效。')
        next_cursor = _string(result.get('next_cursor'),128)
        accepted = []
        for event in events:
            if not isinstance(event,dict):raise ValueError('Open Bamboo 事件格式无效。')
            kind = _string(event.get('kind'),128)
            if event.get('session_epoch') != self.epoch or event.get('capabilities_revision') != self.revision or kind in ('session.changed','capabilities.changed'):
                raise QueueApiError('session_changed')
            cursor = _string(event.get('cursor'),128)
            if kind not in ('printer.status','job.state','command.result'):
                continue  # Append-only event additions are ignored, cursor advances.
            data = event.get('data')
            if not isinstance(data,dict):raise ValueError('Open Bamboo 事件数据无效。')
            device = _string(data.get('device_id'),128)
            if device not in (self.watched or []):raise ValueError('Open Bamboo 事件超出监控范围。')
            record = dict(kind=kind,cursor=cursor,device_id=device)
            if kind == 'job.state':
                job = data.get('job')
                if not isinstance(job,dict):raise ValueError('Open Bamboo 任务事件无效。')
                record.update(state=_string(job.get('state'),128),evidence=_string(data.get('evidence'),128))
            if kind in ('job.state','printer.status'):
                record['generation'] = _string(data.get('connection_generation',''),128,True)
                record['job'] = self._observed_job(data.get('job'))
                record['source'] = data.get('evidence') if kind=='job.state' else 'printer_report'
            self.event_sequence += 1
            record['sequence'] = self.event_sequence
            accepted.append(record)
        self.event_backlog = result['has_more']
        self.cursor = next_cursor
        history=self.events+accepted
        self.events = history[-256:]
        # Obtain current cached status independently. Do not replace the poll
        # cursor with a newer snapshot cursor: events arriving between calls
        # must still be drained, even when has_more is false.

    def snapshot(self, watched=()):
        with self.lock:
            if self.closed:raise QueueApiError('client_closed')
            if self.clock() < self.next_read:
                return self._raw()
            self.next_read = self.clock()+max(.5,self.poll_interval)
            try:
                self.capabilities()
                if not self.client:
                    opened=self._request('client.open',dict(name='Orca Plate Queue read-only',lease_seconds=120))
                    self.client=_string(opened.get('client_id'),128)
                inventory=self._request('devices.list').get('devices')
                if not isinstance(inventory,list) or len(inventory)>100:raise QueueApiError('capacity_exceeded')
                identities=[]
                for row in inventory:
                    if not isinstance(row,dict):raise ValueError('Open Bamboo 设备目录无效。')
                    identity=_string(row.get('device_id'),128)
                    if identity in identities:raise ValueError('Open Bamboo 设备目录重复。')
                    identities.append(identity)
                ids=sorted(identities)
                if len(ids)>self.caps['max_devices']:raise QueueApiError('capacity_exceeded')
                if ids != self.watched:
                    if self.watched is not None:self.observation_epoch = uuid.uuid4().hex
                    result=self._request('watch.set',dict(device_ids=ids))
                    if result.get('device_ids') != ids:raise ValueError('Open Bamboo 监控列表不匹配。')
                    self.cursor=self._printers(result,ids)
                    self.watched=ids
                    self.events=[]
                else:
                    try:
                        self._poll()
                    except QueueApiError as exc:
                        if exc.code=='busy' and exc.retryable:
                            pass
                        elif exc.code=='cursor_expired':
                            self.gaps+=1
                            self.events=[]
                            self.cursor=self._printers(self._request('snapshot.get',dict(device_ids=ids)),ids)
                        else:raise
                    self._printers(self._request('snapshot.get',dict(device_ids=ids)),ids)
                return self._raw()
            except QueueApiError as exc:
                if exc.code == 'client_expired':self.client=''
                if exc.code not in ('busy',):self._invalidate()
                # Avoid error-driven hot retries from several queue workers.
                self.next_read=self.clock()+max(1,self.poll_interval)
                raise
            except Exception:
                self._invalidate()
                self.next_read=self.clock()+1
                raise

    def _raw(self):
        rows=copy.deepcopy(list(self.rows.values()))
        elapsed=max(0,self.clock()-self.cached_at)*1000
        for row in rows:
            row['age_ms']+=elapsed
            row['state_age_ms']+=elapsed
            # Session existence does not assert a per-device cloud transport.
            row['cloud_connected']=row['online'] and self.caps.get('session_state')=='ready'
        return dict(protocol=1,origin='orca-native-queue',cloud_session_reused=True,attached=True,
                    available=self.caps.get('session_state')=='ready',can_submit=False,read_only=True,
                    provider_kind='open_bamboo_api_v1',devices=rows,commands=[],material_mapping_ready=False,
                    refresh_error=READ_ONLY_NOTE if self.caps.get('session_state')=='ready' else '请在 Orca 登录 Bambu Cloud，然后刷新只读连接。',
                    observation=dict(event_count=len(self.events),history_gaps=self.gaps))

    def close(self):
        with self.lock:
            if self.closed:return
            try:
                if self.client:self._request('client.close')
            except (RuntimeError,ValueError):pass
            finally:
                self.closed=True
                self.client=''
                self._invalidate()

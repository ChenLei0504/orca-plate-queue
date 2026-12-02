"""Persistent queue executor. No Orca UI/config APIs are called by its worker."""
from local_paths import fs_path, canonical_path, replace_file
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import threading
import time
import uuid
from queue_domain import blank_print_settings, find_device, validate_print_settings
from printer_models import supports_auto_swap
from object_preview import inspect_object_preview
from task_monitor import new_monitor, reduce_task, strong_identity, matches_task
from local_task_monitor import reduce_local_task, local_task_matches
from completion_policy import has_verified_terminal, has_queue_owned_completion
from swap_support import inspect_user_swap_file


class QueueService:
    ACTIVE = {'RUNNING', 'PREPARE', 'SLICING', 'PAUSE'}
    IDLE = {'IDLE', 'FINISH', 'FAILED'}
    STANDARD_START_TIMEOUT = 600
    STANDARD_FINISH_TIMEOUT = 45
    STOP_CONFIRM_TIMEOUT = 90
    LOCAL_FINISH_SETTLE_SECONDS = 5

    def __init__(self, storage, connection, inspect_model, inspect_swap, default_swap, start_worker=True, clock=time.time, asset_storage=None, asset_owner=None):
        self.root = canonical_path(storage)
        fs_path(self.root).mkdir(parents=True, exist_ok=True)
        self.assets = canonical_path(asset_storage) if asset_storage is not None else self.root / 'assets'
        fs_path(self.assets).mkdir(parents=True, exist_ok=True)
        self._lease = fs_path(self.root / 'executor.lock').open('a+b')
        self._lease.seek(0)
        if os.name == 'nt':
            import msvcrt
            try:
                msvcrt.locking(self._lease.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                self._lease.close()
                raise ValueError('已有另一个 Orca 窗口在管理这条队列，请先关闭原窗口的队列插件。') from None
        self.connection, self.inspect_model, self.inspect_swap = connection, inspect_model, inspect_swap
        self.clock = clock
        self._settle_clock = time.monotonic if clock is time.time else clock
        # Never reload these grants from disk; restart requires live reattachment.
        self._local_started = {}
        self._local_settling = {}
        self.lock = threading.RLock()
        self.closed = threading.Event()
        self.fatal = ''
        self.db = None
        try:
            if asset_storage is not None:
                if not isinstance(asset_owner, str) or not re.fullmatch(r'[0-9a-f]{64}', asset_owner):
                    raise ValueError('缓存所属队列标记无效。')
                owner = fs_path(self.assets / 'owner')
                if not owner.exists():
                    if any(fs_path(self.assets).iterdir()):
                        raise ValueError('缓存目录缺少所属队列标记，已停止使用。')
                    with owner.open('x', encoding='ascii') as stream:
                        stream.write(asset_owner)
                        stream.flush()
                        os.fsync(stream.fileno())
                if owner.read_text(encoding='ascii') != asset_owner:
                    raise ValueError('缓存目录属于另一条队列，已停止使用。')
            self.db = sqlite3.connect(str(fs_path(self.root / 'queue-v3.sqlite3')), check_same_thread=False)
            self.db.execute('PRAGMA journal_mode=WAL')
            self.db.execute('PRAGMA synchronous=FULL')
            self.db.execute('CREATE TABLE IF NOT EXISTS state (id INTEGER PRIMARY KEY CHECK(id=1), payload TEXT NOT NULL)')
            row = self.db.execute('SELECT payload FROM state WHERE id=1').fetchone()
            self.data = json.loads(row[0]) if row else dict(
                schema=3, jobs=[], previews={}, auto_export=False, device_id='', running=False,
                phase='paused', reason='请加入任务并配置打印机。', active=None, dirty_plate=False,
                auto_after_swap=False, events=[], journal=[],
                a1_swap=dict(path=default_swap, source_path=default_swap, nozzle=.4, enabled=True,
                             validated=False, settings=blank_print_settings()))
            if self.data.get('schema') != 3:
                raise ValueError('开发版存档结构不符，请使用独立的 v3 存储目录。')
            if hasattr(connection, 'watch'):
                connection.watch(self.data['device_id'])
            if self.data['running'] or self.data['active']:
                self.data['running'] = False
                self.data['phase'] = 'recovery'
                self.data['reason'] = 'Orca 已重启或插件重新加载。请核对打印机，再选择继续监控或人工处理；不会自动重发。'
                self._note(self.data['reason'])
            self._save()
            self.worker = None
            if start_worker:
                self.worker = threading.Thread(target=self._loop, name='A1PlateQueue', daemon=True)
                self.worker.start()
        except Exception:
            if self.db is not None:
                self.db.close()
            self._lease.close()
            raise

    def _save(self):
        payload = json.dumps(self.data, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
        with self.db:
            self.db.execute('INSERT INTO state VALUES (1,?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload', (payload,))

    def commit(self, mutate):
        with self.lock:
            if self.fatal:
                raise ValueError(self.fatal)
            old = copy.deepcopy(self.data)
            try:
                mutate()
                self._save()
            except Exception:
                self.data = old
                raise

    def snapshot(self):
        with self.lock:
            result = copy.deepcopy(self.data)
            if self.fatal:
                result.update(running=False, reason=self.fatal, phase='recovery')
            return result

    def _note(self, message):
        self.data['events'].append(time.strftime('%m-%d %H:%M:%S') + ' ' + message)
        self.data['events'] = self.data['events'][-150:]

    def _hold(self, reason):
        if self.data.get('active'):
            self._reset_local_completion(self.data['active'])
        def change():
            self.data.update(running=False, phase='recovery' if self.data['active'] else 'paused', reason=reason)
            self.data.pop('connection_gap', None)
            self._note(reason)
        self.commit(change)

    def close(self):
        if self.closed.is_set():
            return
        self.closed.set()
        with self.lock:
            active = copy.deepcopy(self.data['active'])
            try:
                self._hold('队列服务已暂停。已开始的实机打印继续运行；重新加载后需核对任务。' if active else '队列已暂停，可以检查设置后开始。')
            except Exception:
                self.fatal='保存暂停状态失败，重新加载后需核对任务。'
        if active and not active.get('identity') and not active.get('standard_binding'):
            try:
                self.connection.command(dict(action='cancel_submit', request_id='cancel_'+uuid.uuid4().hex,
                                             target=active['request_id']))
            except Exception:
                pass
        if self.worker:
            self.worker.join(timeout=3)
        # Do not close the DB while a native poll is still returning to the worker.
        if not self.worker or not self.worker.is_alive():
            self.db.close()
            if os.name == 'nt':
                import msvcrt
                self._lease.seek(0)
                msvcrt.locking(self._lease.fileno(), msvcrt.LK_UNLCK, 1)
            self._lease.close()

    def freeze(self, info):
        """Keep immutable, content-addressed input; never re-open a user's file to print."""
        source = Path(info['path'])
        # Short filename, full SHA-256 still verified below before use or reuse.
        target = self.assets / (info['sha256'][:32] + '.3mf')
        legacy = self.assets / (info['sha256'] + '.3mf')
        if fs_path(legacy).exists():
            target = legacy
        if not fs_path(target).exists():
            pending = self.assets / (uuid.uuid4().hex + '.part')
            try:
                with fs_path(source).open('rb') as src, fs_path(pending).open('xb') as dst:
                    shutil.copyfileobj(src, dst, 1024*1024)
                    dst.flush()
                    os.fsync(dst.fileno())
                if self.digest(pending) != info['sha256']:
                    raise ValueError('导入期间源文件发生变化，请重新导入。')
                replace_file(pending, target)
            finally:
                fs_path(pending).unlink(missing_ok=True)
        if self.digest(target) != info['sha256']:
            raise ValueError('队列中的本地文件副本已变化。')
        result = copy.deepcopy(info)
        result.update(source_path=str(source), path=str(target))
        return result

    @staticmethod
    def digest(path):
        h = hashlib.sha256()
        with fs_path(path).open('rb') as stream:
            for chunk in iter(lambda: stream.read(1024*1024), b''):
                h.update(chunk)
        return h.hexdigest()

    def job(self, job_id):
        row = next((j for j in self.data['jobs'] if j['id'] == job_id), None)
        if not row:
            raise ValueError('任务已不存在。')
        return row

    def object_preview(self, job_id):
        with self.lock:
            job = self.job(job_id)
            if self.digest(job['path']) != job['sha256']:
                raise ValueError('切片副本校验失败，已禁止按图片选择零件。')
            key = (job['sha256'], str(job['plate']), tuple(str(o['id']) for o in job['objects']))
            cache = getattr(self, '_object_previews', {})
            if key not in cache:
                if len(cache) >= 8:
                    cache.pop(next(iter(cache)))
                cache[key] = inspect_object_preview(job['path'], job['plate'], job['objects'])
                self._object_previews = cache
            return copy.deepcopy(cache[key])

    def waiting(self):
        return [j for j in self.data['jobs'] if j['status'] == '等待']

    def _device(self, connection):
        if connection.get('read_only'):
            raise ValueError('当前为 Open Bamboo 只读连接，不能启动、恢复或控制打印队列。')
        binding = (self.data.get('active') or {}).get('standard_binding')
        if binding and (not connection.get('standard_api') or connection.get('submission_scope') != binding['submission_scope']):
            raise ValueError('正式接口会话范围已变化，请恢复原账号并核对；不会重发任务。')
        if self.data.get('active') and not binding and connection.get('standard_api'):
            raise ValueError('旧桥接任务不能自动转交正式接口，请先核对原任务。')
        d = find_device(connection, self.data['device_id'])
        if not connection.get('available') or not d or not d['online'] or not d['cloud_connected'] or d['age_ms'] > 15000:
            raise ValueError('打印机断线、云端会话中断或状态过期；队列已暂停。')
        return d

    @staticmethod
    def _fault_reason(telemetry):
        details = []
        error = telemetry.get('print_error', 0)
        if error:
            label = f'0x{error:08X}' if type(error) is int and error >= 0 else str(error)
            details.append('打印错误 ' + label)
        count = telemetry.get('hms_count', 0)
        if count:
            details.append(f'{count:g} 条 HMS 设备告警' if type(count) in (int, float) else 'HMS 设备告警')
        return '；'.join(details)

    def _idle(self, connection):
        d = self._device(connection)
        if (d['telemetry'].get('gcode_state') not in self.IDLE or d.get('state_age_ms', 1e9) > 15000
                or connection.get('standard_api') and d.get('standard_state') != 'idle'):
            raise ValueError('需要打印机的最新空闲或已结束状态。')
        fault = self._fault_reason(d['telemetry'])
        if fault:
            raise ValueError('当前没有运行中的打印任务，但设备仍报告：' + fault + '。请在 Orca 的“设备 → 助手(HMS)”或 Handy 查看并处理；刷新后重新检查。')
        return d

    def _asset(self, asset, connection, swap=False):
        if connection.get('standard_api') and swap and not asset.get('no_auto_feed'):
            raise ValueError('请在换盘设置中选择无需自动进料，并确认文件适用性。')
        if self.digest(asset['path']) != asset['sha256']:
            raise ValueError('文件副本校验失败，已禁止发送：' + asset['name'])
        if asset.get('no_auto_feed'):
            if not swap:raise ValueError('无需自动进料仅用于本机 A1 换盘任务。')
            fresh = inspect_user_swap_file(asset['path'], asset['nozzle'])
            fresh.update(no_auto_feed=True,no_auto_feed_confirmed_sha256=asset.get('no_auto_feed_confirmed_sha256'))
        else:
            fresh = self.inspect_swap(asset['path'], asset['nozzle']) if swap else self.inspect_model(asset['path'])
        if fresh['sha256'] != asset['sha256']:
            raise ValueError('切片文件已变化。')
        settings = validate_print_settings(fresh, asset['settings'], connection, self.data['device_id'], require_send=True)
        return fresh, settings

    def preflight(self, connection, need_swap=False):
        with self.lock:
            self._device(connection)
            jobs = self.waiting()
            if not jobs:
                raise ValueError('没有等待中的任务。')
            for row in jobs:
                self._asset(row, connection)
            automatic = self.data.get('plate_mode', 'automatic') == 'automatic'
            if automatic and (len(jobs)>1 or need_swap) and not supports_auto_swap(self._device(connection)['model']):
                raise ValueError('此机型没有自动换盘，只能在每盘结束后手动更换打印板。')
            if need_swap and not automatic:
                raise ValueError('此打印机使用手动换盘，请先安装空白打印板后直接开始。')
            if automatic and (len(jobs) > 1 or need_swap):
                swap = self.data['a1_swap']
                if not swap.get('enabled') or not swap.get('validated'):
                    raise ValueError('连续换盘需要先保存并校验独立换盘文件。')
                self._asset(swap, connection, True)

    def check_swap_test(self, connection, device_id, sha256):
        with self.lock:
            if self.data['running'] or self.data['active']:
                raise ValueError('当前任务仍在执行或等待核对，不能试运行换盘。')
            if device_id != self.data['device_id']:
                raise ValueError('目标打印机已变化，请重新确认换盘试运行。')
            device = self._idle(connection)
            if device['model'] != 'N2S':
                raise ValueError('换盘试运行仅支持 A1。')
            asset = self.data['a1_swap']
            if not asset.get('validated') or not sha256 or asset.get('sha256') != sha256:
                raise ValueError('换盘文件已变化或尚未保存，请重新确认。')
            self._asset(asset, connection, True)

    def run_swap_test(self, connection, device_id, sha256, confirmed, test_id):
        with self.lock:
            if confirmed is not True:
                raise ValueError('请确认在现场且换盘机构及备板已就绪。')
            if not isinstance(test_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,128}', test_id):
                raise ValueError('换盘试运行标识无效，请重新打开确认窗口。')
            if any(j.get('test_id') == test_id for j in self.data['journal']):
                raise ValueError('这次换盘试运行已提交，请核对原任务，不要重复发送。')
            self.check_swap_test(connection, device_id, sha256)
            self._dispatch(connection, swap=True, swap_test_id=test_id)

    def finish_swap_test(self, connection, device_id, attempt_id, confirmed=False):
        """Record an operator's physical completion check; never dispatch a next job."""
        with self.lock:
            a = self.data['active']
            if (not a or a['kind'] != 'swap' or not a.get('swap_test_id')
                    or not attempt_id or attempt_id != a.get('request_id')
                    or device_id != self.data['device_id']):
                raise ValueError('待确认的换盘试运行已变化，请重新核对。')
            if confirmed is not True:
                raise ValueError('请确认换盘已完成、所有机构已停止，且 Handy 没有待启动任务。')
            self._track_local_standard(a)
            monitor = a.get('local_monitor') or {}
            if (monitor.get('terminal') != 'completed' or not monitor.get('seen_running')
                    or not monitor.get('stage', '').startswith('terminal_')):
                raise ValueError('尚未记录到本次换盘的完整启动与完成回报，请核对当前任务。')
            connection = self.connection.snapshot()
            d = self._idle(connection)
            if d['telemetry'].get('subtask_name') not in (None, '', a['tag']):
                raise ValueError('设备当前任务已变化，请重新核对。')
            for key in ('request_id', 'control_id'):
                receipt = self._receipt(connection, a.get(key))
                if receipt and receipt.get('status') == 'working':
                    raise ValueError('任务发送或控制尚未结束，请稍后核对。')
            def change():
                self.data['journal'].append(dict(action='completion', time=self.clock(),
                    request_id=a['request_id'], test_id=a['swap_test_id'], kind='swap',
                    outcome='operator_confirmed', local_monitor=copy.deepcopy(monitor),
                    operator_confirmed_end=True))
                self.data['journal'] = self.data['journal'][-1000:]
                self.data.update(active=None, running=False, phase='paused', dirty_plate=True,
                    reason='换盘试运行已人工确认完成；队列保持暂停，未发送后续任务。')
                self._note(self.data['reason'])
            self.commit(change)

    def start(self, connection, bed_clear=False, swap_first=False):
        with self.lock:
            if self.data['active']:
                raise ValueError('有未核对的执行记录，请使用“继续监控当前任务”或“确认任务已结束”。')
            self._idle(connection)
            self.preflight(connection, need_swap=swap_first)
            if not swap_first and bed_clear is not True:
                raise ValueError('开始前请确认已安装空白打印板，且换盘机构已经就绪。')
            def change():
                self.data.update(running=True, phase='between' if swap_first else 'ready', reason='', dirty_plate=bool(swap_first))
                self.data.pop('paused_after_job', None)
                self._note('换盘后继续队列。' if swap_first else '已确认空白打印板，开始队列。')
            self.commit(change)

    def resume_monitor(self, connection):
        with self.lock:
            a = self.data['active']
            if not a:
                raise ValueError('没有需要恢复监控的任务。')
            d = self._device(connection)
            if a.get('standard_binding'):
                self._observe_standard(a)
                # An explicit operator request may reattach observation after a
                # host restart, but only to the same live printer task. No resend
                # or completion evidence is manufactured from a retained FINISH.
                observer = getattr(self.connection,'observe_printer_task',None)
                observation = observer(a['standard_binding']) if observer else None
                if observation:
                    current = observation.get('job') or {}
                    old_monitor = a.get('local_monitor') or {}
                    if (observation.get('fresh') is True and observation.get('history_complete',True)
                            and observation.get('device_id') == self.data['device_id']
                            and current.get('state') in ('printing','paused')
                            and current.get('task_tag') == a['tag'] and current.get('job_key')
                            and (not old_monitor.get('job_key') or current['job_key']==old_monitor['job_key'])):
                        baseline = dict(observation,events=[])
                        monitor = reduce_local_task(None,baseline,a['tag'])
                        def reattach():
                            self.data['journal'].append(dict(action='observation_reattached',time=self.clock(),
                                request_id=a['request_id'],previous_monitor=copy.deepcopy(old_monitor)))
                            self.data['journal'] = self.data['journal'][-1000:]
                            a.update(local_monitor=monitor)
                            a.pop('standard_wait_since',None)
                        self.commit(reattach)
                self.commit(lambda: self.data.update(running=True, phase='monitoring'))
                self._tick_standard(a)
                return
            result=reduce_task(a,d,self.clock())
            if result['decision'] in ('conflict','ambiguous'):
                raise ValueError(result['detail'])
            if not result['observed_running'] and d['telemetry'].get('gcode_state') in self.IDLE:
                raise ValueError('此前未记录到本盘实际开始打印，不能仅恢复监控。若本盘已成功，请选择“确认本盘已完成并继续”；若中止，请确认任务已结束。')
            identity=result['identity'] or self._identity(d,dict(a,identity={}))
            buffered_end=result['decision'] in ('completed','failed')
            if not buffered_end and not matches_task(d['telemetry'],a['tag'],identity):
                raise ValueError('当前实机任务身份不匹配，不能恢复。若已停止，请核对后选择“确认任务已结束”。')
            if result['observed_running'] and d['telemetry'].get('gcode_state') in ('FINISH','FAILED') and not buffered_end:
                # Explicit reattachment after a host restart establishes a new counter baseline.
                result['monitor'].update(run_event=d.get('state_event',0)-1,run_epoch=d.get('monitor_epoch',''))
                result['monitor'].update(baseline_event=d.get('state_event',0)-1,baseline_epoch=d.get('monitor_epoch',''))
            def change():
                a['monitor']=result['monitor']
                a['seen_running']=result['observed_running']
                a['identity'] = identity if result['observed_running'] else {}
                a['start_event'] = d.get('state_event', 0) - (1 if d['telemetry'].get('gcode_state') in ('FINISH','FAILED') and a['seen_running'] else 0)
                self.data.update(running=True, phase='stopping' if a.get('stop_intent') else 'monitoring', reason='')
                self._note('用户核对后恢复监控；未重发打印。')
            self.commit(change)

    def completion_review(self, connection, attempt_id):
        """Validate a user-reviewed completion without manufacturing a RUNNING event."""
        with self.lock:
            a=self.data['active']
            if self.data['running'] or not a or a['kind']!='model' or attempt_id!=a['request_id']:
                raise ValueError('待核对的打印任务已变化，请重新打开本盘完成检查。')
            if a.get('standard_binding'):
                raise ValueError('正式接口尚未提供匹配的完成证据，请在 Handy 核对后记录任务结束。')
            d=self._idle(connection);t=d['telemetry']
            if t.get('gcode_state')!='FINISH' or type(t.get('mc_percent')) not in (int,float) or t['mc_percent']<100:
                raise ValueError('设备尚未回报本盘成功完成（FINISH / 100%），不能按成功完成继续。')
            identity=self._identity(d,a if a.get('seen_running') else dict(a,identity={}))
            if not identity:
                raise ValueError('设备当前任务名称或身份与本盘不符，请人工核对；不会继续换盘。')
            if a.get('stop_intent')=='pause':
                raise ValueError('本盘已要求停止整个队列，请先记录结束，再单独检查并开始后续任务。')
            for key in ('request_id','control_id'):
                receipt=self._receipt(connection,a.get(key))
                if receipt and receipt.get('status')=='working':
                    raise ValueError('本盘发送或操作还未结束，请稍后重新核对。')
            if self.waiting():
                self.preflight(connection,need_swap=self.data.get('plate_mode','automatic')=='automatic')
            return identity

    def complete_continue(self, connection, attempt_id, confirmed=False):
        with self.lock:
            if confirmed is not True:
                raise ValueError('请确认本盘实际打印成功、Handy 无待启动任务，且换盘机构及备板已就绪。')
            identity=self.completion_review(connection,attempt_id)
            # Keep the original observed-history bit; the operator confirmation is separate.
            self._finish(reviewed_identity=identity)

    def reconcile(self, connection, bed_clear):
        with self.lock:
            if self.data['running']:
                raise ValueError('先暂停队列，再进行人工核对。')
            self._idle(connection)
            a = self.data['active']
            if a:
                receipt = self._receipt(connection, a['request_id'])
                if receipt and receipt.get('status') == 'working':
                    raise ValueError('上传还未结束，请取消上传并等待发送进程返回，避免任务稍后启动。')
                # After restart an upload receipt may be lost. Operator explicitly
                # checks Handy/cloud pending tasks; never silently resend this attempt.
            def change():
                if a and a['kind'] == 'model':
                    self.job(a['job_id'])['status'] = '已中止'
                self.data.update(active=None, running=False, phase='paused', dirty_plate=not bed_clear,
                                 reason='已人工核对结束。可开始新任务，或先执行一次换盘。')
                self._note('人工核对：当前任务及云端待发任务已结束；未自动重试。')
            self.commit(change)

    def confirm_plate(self, connection):
        with self.lock:
            if self.data['phase'] != 'confirm_plate':
                raise ValueError('当前不在等待新盘确认。')
            self._idle(connection)
            self.commit(lambda: self.data.update(running=True, phase='ready', dirty_plate=False, reason=''))

    @staticmethod
    def _receipt(connection, request_id):
        return next((r for r in connection.get('commands', []) if r.get('request_id') == request_id), None)

    @staticmethod
    def _identity(device, active):
        t = device['telemetry']
        if active.get('standard_binding'):
            jid = active.get('standard_job_id')
            return {'job_id': jid} if jid and device.get('standard_job_id') == jid and t.get('subtask_name') == active['tag'] else None
        old=(active.get('monitor') or {}).get('identity') or strong_identity(active.get('identity',{}))
        return (old or strong_identity(t)) if matches_task(t,active['tag'],old) else None

    def _request(self, request, kind):
        # Every intent reaches durable storage BEFORE crossing the machine boundary.
        request = dict(request, request_id='q_'+uuid.uuid4().hex)
        active = self.data.get('active') or {}
        if active.get('standard_binding'):
            if request['action'] not in ('submit','pause','resume','stop'):
                raise ValueError('正式接口暂不支持此操作，请在 Handy 核对。')
            request['submission_scope'] = active['standard_binding']['submission_scope']
            if request['action'] != 'submit':
                request['expected_job_id'] = active.get('standard_job_id')

        def change():
            self.data['journal'].append(dict(request_id=request['request_id'], action=request['action'],
                tag=request.get('tag',''), time=self.clock(), outcome='intent'))
            if request['action'] == 'submit':
                self.data['journal'][-1]['materials'] = copy.deepcopy({k: request[k] for k in ('use_ams','ams_mapping','ams_mapping_info')})
            self.data['journal'] = self.data['journal'][-1000:]
            if kind:
                self.data['active'][kind] = request['request_id']
        self.commit(change)
        try:
            self.connection.command(request)
        except Exception as exc:
            self._hold('指令发送结果不明，请核对设备；不会自动重发。' + str(exc))
            return False
        def accepted():
            next(r for r in reversed(self.data['journal']) if r['request_id']==request['request_id'])['outcome'] = 'accepted'
        self.commit(accepted)
        return True

    def set_pause_after(self, job_id, enabled):
        """Persist a scheduling boundary without sending any printer command."""
        with self.lock:
            if type(enabled) is not bool:
                raise ValueError('暂停设置无效。')
            row = self.job(job_id)
            active = self.data.get('active')
            is_current = active and active['kind'] == 'model' and active.get('job_id') == job_id
            if row['status'] in ('已完成', '已中止') or (row['status'] != '等待' and not is_current):
                raise ValueError('该任务已结束或状态已变化，请刷新后选择暂停位置。')
            def change():
                row['pause_after'] = enabled
                self._note(('已设置此盘完成后暂停：' if enabled else '已取消此盘完成后暂停：') + row['name'])
            self.commit(change)

    def stop(self, connection, continue_queue=False):
        with self.lock:
            a = self.data['active']
            if not a:
                self._hold('队列已暂停；未向打印机发送停止指令。')
                return
            if a['kind'] == 'swap' and continue_queue:
                raise ValueError('换盘动作执行中不能跳过。请暂停并核对机构。')
            if continue_queue and a.get('stop_intent') == 'pause':
                raise ValueError('已选择暂停整条队列；停止完成后再手动继续。')
            try:
                d = self._device(connection)
            except ValueError:
                if continue_queue:
                    raise
                self._hold('连接已中断，已暂停本机队列；未确认当前打印停止，请在打印机或 Handy 处理。')
                return
            identity = self._identity(d, a)
            def change():
                a['stop_intent'] = 'continue' if continue_queue else 'pause'
                a['stop_since'] = self.clock()
                self.data.update(running=True, phase='stopping', reason='等待当前任务停止确认。')
                self._note('结束本盘后换盘继续。' if continue_queue else '停止当前打印并暂停整条队列。')
            self.commit(change)
            if identity:
                self._request(dict(action='stop', device_id=self.data['device_id'], tag=a['tag'], identity=identity), 'control_id')
            elif a.get('standard_binding'):
                self._hold('正式接口尚未确认当前任务身份，请在 Handy 停止并核对；未发送停止指令。')
            elif not a.get('identity'):
                self._request(dict(action='cancel_submit', target=a['request_id']), 'cancel_id')
            else:
                self._hold('当前实机任务身份已变化，未向其他任务发送停止。')

    def control(self, connection, action, objects=None):
        with self.lock:
            a = self.data['active']
            if not a or a['kind'] != 'model' or self.data['phase'] not in ('monitoring', 'recovery'):
                raise ValueError('当前没有可操作的模型盘。')
            d = self._device(connection)
            identity = self._identity(d, a)
            if not identity:
                raise ValueError('当前实机任务身份不匹配。')
            if action not in ('pause','resume','skip'):
                raise ValueError('无效的打印操作。')
            if a.get('pending_skip'):
                raise ValueError('上一条跳过指令尚未由设备确认，请等待或暂停核对。')
            extra = {}
            if action == 'skip' and a.get('standard_binding'):
                raise ValueError('正式接口暂不支持跳过零件，请在 Handy 操作。')
            if action == 'skip':
                job = self.job(a['job_id'])
                valid = {int(o['id']) for o in job['objects']}
                done = set(a.get('skipped', [])) | set(d['telemetry'].get('s_obj', []))
                if not isinstance(objects, list) or not objects or any(type(o) is not int or o not in valid for o in objects):
                    raise ValueError('请选择本盘真实零件。')
                selected = done | set(objects)
                if selected >= valid:
                    self.stop(connection, continue_queue=True)
                    return
                if not job['label_markers']:
                    raise ValueError('切片未包含原生零件跳过标记，请在 Orca 启用标记对象后重新切片。')
                extra['objects'] = sorted(selected)
                self.commit(lambda: a.update(pending_skip=dict(objects=sorted(selected), since=self.clock())))
            if self._request(dict(action=action, device_id=self.data['device_id'], tag=a['tag'], identity=identity, **extra), 'control_id'):
                self.commit(lambda: self._note('已发送'+{'pause':'暂停打印','resume':'继续打印','skip':'跳过零件'}[action]+'，等待设备回报。'))

    def _dispatch(self, connection, swap=False, swap_test_id=None):
        if hasattr(self.connection, 'upload_slot'):
            with self.connection.upload_slot() as ready:
                if not ready:
                    if swap_test_id:
                        raise ValueError('正在上传其他任务，请稍后重新检查并确认试运行。')
                    reason = '等待其他打印机完成文件上传，随后发送本机任务。'
                    if self.data.get('reason') != reason:
                        self.commit(lambda:self.data.update(reason=reason))
                    return
                return self._dispatch_unlocked(connection, swap, swap_test_id)
        return self._dispatch_unlocked(connection, swap, swap_test_id)

    def _dispatch_unlocked(self, connection, swap=False, swap_test_id=None):
        if swap and not supports_auto_swap(self._device(connection)['model']):
            raise ValueError('此机型没有自动换盘，已禁止发送机械换盘任务。')
        asset = self.data['a1_swap'] if swap else self.waiting()[0]
        self._idle(connection)
        fresh, settings = self._asset(asset, connection, swap)
        count = 1 if settings['source']=='none' else fresh.get('filament_count', max((int(f['id']) for f in fresh['filaments']), default=1))
        if not 1 <= count <= 128:
            raise ValueError('切片耗材索引范围无效。')
        mapping = [-1] * count
        if settings['source'] == 'ams':
            for source, slot in settings['mapping'].items():
                match = re.fullmatch(r'ams/(\d+)/tray/(\d+)', slot)
                if not match or not (0 <= int(match[1]) <= 15 and 0 <= int(match[2]) <= 3) or not 1 <= int(source) <= count:
                    raise ValueError('耗材索引或 AMS 槽位不受支持。')
                mapping[int(source)-1] = int(match[1])*4+int(match[2])
        # Match the native sender's third mapping table as well as its slot arrays.
        # Keep sparse project indices: source 9 belongs at index 8, never index 0.
        detail = [dict(ams=-1, targetColor='', filamentId='', filamentType='') for _ in range(count)]
        slots = {s['id']:s for s in self._device(connection)['slots']}
        def wire_color(value):
            color = value.lstrip('#').upper()
            return color+'FF' if len(color)==6 else color
        for material in fresh.get('filaments', []):
            source = material['id']
            if source not in settings['mapping']:
                continue
            index = int(source)-1
            if not 0 <= index < count:
                raise ValueError('切片耗材编号超出映射范围。')
            slot = slots[settings['mapping'][source]]
            detail[index].update(ams=mapping[index], filamentId=material.get('profile_id',''),
                filamentType=material['type'], sourceColor=wire_color(material.get('color','')),
                targetColor=wire_color(slot.get('color','')))
            if material.get('nozzle_id') in (0,1):
                detail[index]['nozzleId']=material['nozzle_id']
        if settings['source']=='none':mapping,detail=[],[]
        tag = 'oq_'+uuid.uuid4().hex
        def prepare():
            self.data['active'] = dict(kind='swap' if swap else 'model', job_id=None if swap else asset['id'],
                tag=tag, request_id='', created=self.clock(), identity={}, seen_running=False,
                start_event=0, stop_intent=None, skipped=[], mapping=copy.deepcopy(settings['mapping']))
            if swap_test_id:
                self.data['active']['swap_test_id'] = swap_test_id
                self.data['running'] = True
                self.data['journal'].append(dict(action='swap_test',test_id=swap_test_id,time=self.clock()))
            if connection.get('standard_api'):
                scope = connection.get('submission_scope')
                if not scope:raise ValueError('正式接口提交范围尚未就绪。')
                self.data['active']['standard_binding'] = dict(submission_scope=scope, device_id=self.data['device_id'], tag=tag)

            self.data['active']['monitor']=new_monitor(self._device(connection))
            self.data.update(phase='sending', reason='正在发送独立换盘文件。' if swap else '正在发送本盘切片。', dirty_plate=True)
            if not swap:
                asset['status'] = '发送中'
            asset['last_mapping'] = copy.deepcopy(settings['mapping'])
            for source, slot in settings['mapping'].items():
                if slot != asset['settings'].get('mapping', {}).get(source):
                    label = next((s.get('label', slot) for s in self._device(connection)['slots'] if s['id'] == slot), slot)
                    self._note('跨盘续料：切片耗材 '+source+' 改用 '+label+'。')
            self._note('发送：' + asset['name'])
        self.commit(prepare)
        self._request(dict(action='submit', device_id=self.data['device_id'], tag=tag,
            path=str(fs_path(asset['path'])), sha256=asset['sha256'], plate=int(fresh['plate']), ams_mapping=mapping,
            ams_mapping_info=detail,
            use_ams=settings['source']=='ams', options=settings['options'],
            bed_type=fresh.get('bed_type','auto'),
            **(dict(supply='none',task_role='swap',no_auto_feed_confirmed_sha256=asset['no_auto_feed_confirmed_sha256']) if settings['source']=='none' else {})), 'request_id')

    def _finish(self, stopped=False, reviewed_identity=None):
        a = self.data['active']
        kind, intent = a['kind'], a.get('stop_intent')
        pause_after = kind == 'model' and self.job(a['job_id']).get('pause_after') is True
        def change():
            self.data['journal'].append(dict(action='completion',time=self.clock(),request_id=a['request_id'],
                job_id=a.get('job_id'),kind=kind,outcome='reviewed' if reviewed_identity is not None else 'stopped' if stopped else 'completed',
                monitor=copy.deepcopy(a.get('monitor',{})),
                completion_decision=copy.deepcopy(a.get('completion_decision')),
                standard_observation=copy.deepcopy(a.get('standard_observation')),
                local_monitor=copy.deepcopy(a.get('local_monitor'))))
            self.data['journal']=self.data['journal'][-1000:]
            if reviewed_identity is not None:
                self.data['running']=True
                self._note('用户核对确认本盘打印成功，恢复本机队列；未重发已完成任务。')
            if kind == 'model':
                self.job(a['job_id'])['status'] = '已中止' if stopped else '已完成'
                self.job(a['job_id']).pop('pause_after', None)
            self.data['active'] = None
            self._local_started.pop(a['request_id'],None)
            self._local_settling.pop(a['request_id'],None)
            if a.get('swap_test_id'):
                self.data.update(running=False, phase='paused', dirty_plate=True,
                    reason='换盘试运行已结束，请核对机构和打印板；未启动后续打印。')
            elif intent == 'pause' or (stopped and intent != 'continue'):
                self.data.update(running=False, phase='paused', reason='当前任务已停止，整条队列暂停。')
            elif pause_after:
                self.data.update(running=False, phase='paused', dirty_plate=True,
                                 paused_after_job=a['job_id'], reason='已在指定盘结束后暂停队列；保留当前打印板，未执行换盘或发送下一盘。')
            elif kind == 'swap':
                if stopped:
                    self.data.update(running=False, phase='paused', reason='换盘未完成，请人工核对机构和打印板。')
                elif self.data['auto_after_swap']:
                    self.data.update(phase='ready', dirty_plate=False, reason='')
                else:
                    self.data.update(running=False, phase='confirm_plate', reason='换盘程序已完成，请确认新板确实就位。')
            elif self.waiting():
                if self.data.get('plate_mode', 'automatic') == 'manual':
                    self.data.update(running=False, phase='confirm_plate', reason='本盘已结束。请更换或清空打印板，确认新板就位后继续本机队列。')
                else:
                    self.data.update(phase='between', reason='本盘已结束，准备独立换盘。')
            else:
                self.data.update(running=False, phase='completed', reason='队列结束，最后一盘留在打印机上。')
            self._note(self.data['reason'] or '实机回报本任务已结束。')
        self.commit(change)

    def _observe_standard(self, active):
        binding = dict(active['standard_binding'], request_id=active['request_id'])
        return self.connection.observe_submission(binding)

    def _track_device_fault(self, active, telemetry):
        # Missing fields after reconnect do not clear a previously reported fault.
        previous = active.get('device_fault_wait', {})
        fields = set(previous.get('fields', []))
        fields.update(k for k in ('print_error', 'hms_count') if telemetry.get(k))
        waiting = bool(fields) and any(telemetry.get(k) != 0 for k in fields)
        if waiting:
            detail = self._fault_reason(telemetry) or previous.get('detail', '')
            state = dict(fields=sorted(fields), detail=detail)
            if state != previous:
                def changed():
                    active['device_fault_wait'] = state
                    self._note('设备告警，持续监控本盘；等待告警清除后再核对任务，不发送后续任务。')
                self.commit(changed)
        elif previous:
            def cleared():
                active.pop('device_fault_wait', None)
                active.pop('standard_wait_since', None)
                self._note('设备告警已清除，正在核对原任务；下一盘仍检查可用耗材。')
            self.commit(cleared)
        return waiting

    def _track_local_standard(self, active):
        observer=getattr(self.connection,'observe_printer_task',None)
        if observer is None:return
        try:
            observation=observer(active['standard_binding'])
            if observation is None:return
            monitor=reduce_local_task(active.get('local_monitor'),observation,active['tag'])
        except (RuntimeError,ValueError,OSError):
            # A later observation epoch/gap check prevents bridging lost history.
            return
        previous=active.get('local_monitor')
        current=observation.get('job') or {}
        if (monitor.get('seen_running') and monitor.get('stage')!='review'
                and observation.get('fresh') is True and observation.get('history_complete') is True
                and (previous is None or not previous.get('seen_running') or current.get('state') in ('printing','paused')
                     and current.get('task_tag')==active['tag'] and current.get('job_key')==monitor.get('job_key'))):
            self._local_started[active['request_id']] = (monitor['epoch'],monitor['generation'],monitor['job_key'])
        if monitor != previous:
            self.commit(lambda:active.update(local_monitor=monitor))
        return observation

    def _reset_local_completion(self, active):
        self._local_settling.pop(active['request_id'],None)
        if active.get('local_completion'):
            self.commit(lambda:active.pop('local_completion',None))

    def _try_local_completion(self, active, device, observation, receipt, job):
        key=active['request_id']
        if not has_queue_owned_completion(active,device,observation,receipt,job,self._local_started.get(key)):
            self._reset_local_completion(active)
            return False
        now=self._settle_clock()
        context=self._local_started[key]
        pending=self._local_settling.get(key)
        if not pending or pending['context']!=context or now<pending['since']:
            pending=dict(context=context,since=now,checks=0)
            self._local_settling[key]=pending
        pending['checks']+=1
        if now-pending['since']>=self.LOCAL_FINISH_SETTLE_SECONDS and pending['checks']>=2:
            def record():
                active['completion_decision']=dict(source='queue_device_history',policy='finish_idle_v1',
                    request_id=key,device_id=device['id'],task_tag=active['tag'],job_key=context[2],
                    connection_generation=context[1],observation_epoch=context[0],
                    stable_seconds=now-pending['since'],checks=pending['checks'],observed_at=self.clock())
            self.commit(record)
            self._finish()
        else:
            message='已跟踪到本盘完成，正在复核设备持续空闲；确认后按队列设置继续。'
            if active.get('local_completion') is None or self.data['reason']!=message:
                def waiting():
                    active['local_completion']=dict(state='settling',source='queue_device_history')
                    self.data.update(phase='stopping' if active.get('stop_intent') else 'monitoring', reason=message)
                self.commit(waiting)
        return True

    def _tick_standard(self, active):
        observation=self._track_local_standard(active)
        # Only query the persisted key. Never reconstruct an identity from
        # a title, progress, cloud acknowledgement or a stage-2 job_key.
        try:
            observed = self._observe_standard(active)
        except Exception as exc:
            self._reset_local_completion(active)
            if getattr(exc, 'retryable', False):
                self._hold_if_stop_unconfirmed(active)
                return
            self._hold('正式接口任务回执尚待核对；不会自动重发或换盘。' + str(exc))
            return
        receipt, job = observed['receipt'], observed['job']
        previous = active.get('standard_job_id')
        if previous and previous != job['job_id']:
            self._hold('正式接口回执与原任务不匹配。');return
        # Receipt observation can take time. Check current device availability
        # again before consuming terminal evidence; never reuse a stale idle frame.
        try:
            if (active.get('local_monitor') or {}).get('terminal'):
                # Read history and status again AFTER receipt lookup, even on
                # older libraries whose job.get only reports dispatch state.
                before=observation
                observation=self._track_local_standard(active)
                if before and observation and (before['epoch'],before['generation'])!=(observation['epoch'],observation['generation']):
                    self._hold('正式接口回执与原任务不匹配。')
                    return
            device = self._device(self.connection.snapshot())
        except (OSError, TimeoutError, ValueError):
            self._reset_local_completion(active)
            self._wait_for_connection()
            return
        if device.get('state_age_ms', 1e9) > 15000:
            self._reset_local_completion(active)
            self._wait_for_connection()
            return
        self._connection_restored(active)
        state = device['telemetry'].get('gcode_state')
        live = (device.get('standard_job_id') == job['job_id']
                and device['telemetry'].get('subtask_name') == active['tag'])
        if device.get('standard_job_id') and not live and state in self.ACTIVE:
            self._hold('当前实机任务身份已变化，未向其他任务发送停止。');return
        local_live = local_task_matches(active, device) and state in ('RUNNING','PAUSE')
        proof = job.get('terminal') or {}
        terminal = has_verified_terminal(job, device, active['tag'], active)
        waiting_fault = self._track_device_fault(active, device['telemetry'])
        detail = '正式接口已接收任务，等待打印机关联回报；发送成功不代表打印完成。'
        if (live or local_live) and state in ('RUNNING','PAUSE'):
            detail = '当前打印已暂停，可在本页或 Handy 继续打印。' if state=='PAUSE' else ''
        if active.get('stop_intent'):
            detail = '等待当前任务停止确认。'
        if waiting_fault:
            detail = '设备告警，持续监控本盘；等待告警清除后再核对任务，不发送后续任务。'
        def record():
            active['standard_job_id'] = job['job_id']
            active['standard_observation'] = observed
            if local_live:
                active.pop('standard_wait_since',None)
            if local_live and active['kind']=='model':
                self.job(active['job_id'])['status'] = '打印中'
            if live and state in self.ACTIVE:
                active['standard_seen_active'] = True
                active.pop('standard_wait_since', None)
            if live and state in ('RUNNING','PAUSE'):
                active['seen_running'] = True
                active['identity'] = {'job_id': job['job_id']}
                if active['kind']=='model':self.job(active['job_id'])['status'] = '打印中'
            self.data['reason'] = detail
            self.data['phase'] = 'stopping' if active.get('stop_intent') else 'monitoring'
        identity_changed = live and state in self.ACTIVE and (
            not active.get('standard_seen_active') or active.get('standard_wait_since') is not None
            or state in ('RUNNING','PAUSE') and not active.get('seen_running'))
        local_status_changed = local_live and active['kind']=='model' and self.job(active['job_id'])['status'] != '打印中'
        if active.get('standard_observation') != observed or identity_changed or local_status_changed or (local_live and active.get('standard_wait_since') is not None) or ((live or local_live) and state in self.ACTIVE and self.data['reason'] != detail):
            self.commit(record)
        if receipt['state'] in ('failed','cancelled') and receipt['dispatch']=='not_sent':
            self._hold('正式接口确认任务未发送，请核对后处理；不会自动重试。');return
        if (live and proof.get('source') == 'printer_report'
                and proof.get('correlation') == 'matched' and proof.get('state') == job['state']
                and proof.get('connection_generation') == device.get('connection_generation')
                and ((job['state'] == 'completed' and state == 'FAILED')
                     or (job['state'] in ('failed', 'cancelled') and state == 'FINISH'))):
            self._hold('本盘任务回执与打印机结果冲突，请核对本盘。队列已暂停。')
            return
        if waiting_fault:
            self._reset_local_completion(active)
            if self._hold_if_stop_unconfirmed(active):
                return
            if active['kind'] == 'swap' or job['state'] in ('failed','cancelled'):
                self._hold('任务未完成且设备仍有告警，请处理后人工核对；不会自动换盘。')
            elif self.data['reason'] != detail:
                self.commit(lambda: self.data.update(reason=detail))
            return
        if terminal:
            self.commit(lambda:active.update(completion_decision=dict(source='native_correlated',policy='native_terminal_v1')))
            self._finish(stopped=job['state'] != 'completed');return
        if self._try_local_completion(active,device,observation,receipt,job):
            return
        if active.get('stop_intent'):
            if not self._hold_if_stop_unconfirmed(active) and self.data['reason'] != detail:
                self.commit(lambda: self.data.update(reason=detail))
            return
        if (live and state in self.ACTIVE) or local_live:
            return
        # A newly accepted upload can still see IDLE or the previous plate's
        # FINISH frame. Neither is evidence that this attempt has ended.
        observed_start=bool(active.get('standard_seen_active') or active.get('seen_running') or (active.get('local_monitor') or {}).get('seen_running'))
        unbound_positive=job['state']=='completed' and not live and not observed_start
        awaiting_start=not observed_start and (job['state'] not in ('completed','failed','cancelled') or unbound_positive)
        if awaiting_start:
            since, limit = active['created'], self.STANDARD_START_TIMEOUT
            message = '任务已受理，正在等待打印机启动并关联本盘；不会重复发送。'
            expired = '等待本次任务启动超过十分钟，请核对设备和云端待发任务。'
        else:
            if active.get('standard_wait_since') is None:
                self.commit(lambda: active.update(standard_wait_since=self.clock()))
            since, limit = active['standard_wait_since'], self.STANDARD_FINISH_TIMEOUT
            message = '正在等待正式接口补齐本盘的完成证据；后续任务暂不发送。'
            expired = '设备已结束或空闲，但正式接口尚未提供匹配的完成证据，请人工核对；不会自动进入下一盘。'
            if job['state'] == 'completed' and proof.get('source') == 'printer_report' and proof.get('correlation') == 'matched':
                if proof.get('quiescent') is not True:
                    message = '本盘已收到关联完成回报，但联网组件尚未确认结束代码执行完毕；不会自动换盘或续打。'
                elif type(proof.get('error_code')) not in (int,float) or proof['error_code'] != 0:
                    message = '本盘已收到关联完成回报，但完成错误码尚未确认无错误；不会自动换盘或续打。'
                elif proof.get('connection_generation') != device.get('connection_generation'):
                    message = '本盘完成回报与当前连接不一致，正在重新核对；不会重复发送任务。'
                elif device.get('standard_state') != 'idle':
                    message = '本盘已收到关联完成回报，正在等待打印机明确空闲；不会自动换盘或续打。'
                if message != '正在等待正式接口补齐本盘的完成证据；后续任务暂不发送。':
                    expired = message
        if state in self.ACTIVE:
            message = '设备正在打印，但尚未核对为本盘任务；请核对后继续监控。'
            expired = message
        if self.clock() - since >= limit:
            self._hold(expired)
        elif self.data['reason'] != message:
            self.commit(lambda: self.data.update(reason=message))

    def _hold_if_stop_unconfirmed(self, active):
        if (not active.get('stop_intent')
                or self.clock() - active.get('stop_since', active['created']) < self.STOP_CONFIRM_TIMEOUT):
            return False
        self._hold('尚未确认当前任务停止，请在 Handy 核对；不会自动换盘。')
        return True

    def _wait_for_connection(self):
        # Keep the accepted attempt and its evidence. A network timeout alone is
        # not a reason to abandon monitoring or to send another print command.
        if self.data.get('active'):
            self._reset_local_completion(self.data['active'])
        if self.data.get('connection_gap') is not None:
            return
        def change():
            self.data['connection_gap'] = dict(since=self.clock())
            a = self.data['active']
            if a:
                monitor = copy.deepcopy(a.get('monitor') or new_monitor({}))
                monitor.setdefault('connection_gap_since', self.clock())
                monitor['stage'] = 'reconnecting'
                a['monitor'] = monitor
            self.data['reason'] = '连接暂时中断，正在持续重连；恢复后核对原任务，后续任务暂不发送。'
            self._note(self.data['reason'])
        self.commit(change)

    def _connection_restored(self, active):
        had_gap = self.data.get('connection_gap') is not None
        monitor = (active.get('monitor') or {}) if active else {}
        standard = bool(active and active.get('standard_binding'))
        clear_standard_marker = standard and monitor.get('stage') == 'reconnecting'
        if not had_gap and not clear_standard_marker:
            return

        def restored():
            if had_gap:
                self.data.pop('connection_gap', None)
                for key in ('sync_since', 'idle_since', 'connection_gap_since'):
                    monitor.pop(key, None)
                if standard:
                    # Time without a connection is not time spent checking a finish.
                    active.pop('standard_wait_since', None)
                self.data['reason'] = ''
                self._note('连接状态已恢复，正在核对原任务与打印板状态。')
            if clear_standard_marker:
                # The standard API does not run the legacy monitor reducer.
                monitor.pop('stage', None)
                monitor.pop('connection_gap_since', None)

        self.commit(restored)

    def tick(self, connection=None):
        with self.lock:
            if self.closed.is_set() or self.fatal or not self.data['running']:
                return
            try:
                connection = connection if connection is not None else self.connection.snapshot()
            except (OSError, TimeoutError):
                self._wait_for_connection()
                return
            a = self.data['active']
            try:
                d = self._device(connection)
            except ValueError:
                self._wait_for_connection()
                return
            # Fresh temperatures alone cannot establish a fresh task state.
            if d.get('state_age_ms', 1e9) > 15000:
                self._wait_for_connection()
                return
            if a and a.get('standard_binding'):
                self._tick_standard(a)
                return
            self._connection_restored(a)
            t = d['telemetry']
            fault = self._fault_reason(t)
            # Model alerts block scheduling, not observation. In particular,
            # AMS refill can finish without the queue sending a resume command.
            # Swap faults and faults before dispatch still require review.
            if fault and (not a or a['kind'] != 'model'):
                self._hold('设备报告：' + fault + '。本机队列暂停，请在 Orca 的“设备 → 助手(HMS)”或 Handy 处理后继续监控。')
                return
            if not a:
                if not self.waiting():
                    self.commit(lambda: self.data.update(running=False, phase='completed', reason='队列结束，最后一盘保留。'))
                    return
                if self.data['phase'] == 'between':
                    if not self.data['a1_swap'].get('enabled'):
                        raise ValueError('独立换盘未启用，队列暂停。')
                    self._dispatch(connection, True)
                elif self.data['phase'] == 'ready':
                    self._dispatch(connection)
                return
            status = t.get('gcode_state', '')
            receipt = self._receipt(connection, a['request_id'])
            control = self._receipt(connection, a.get('control_id'))
            if control and control.get('status') == 'failed':
                self._hold('打印操作未被联网库接受，请在 Handy 核对当前打印。')
                return
            result=reduce_task(a,d,self.clock())
            waiting_fault = self._track_device_fault(a, t)
            if waiting_fault and result['decision'] not in ('conflict', 'ambiguous'):
                detail = a['device_fault_wait']['detail']
                result['detail'] = ('设备告警，持续监控本盘；等待告警清除后再核对任务，不发送后续任务。'
                                    + ('\n设备报告：' + detail if detail else ''))
            if result['monitor']!=a.get('monitor') or result['detail']!=self.data['reason']:
                def observed():
                    first=result['observed_running'] and not a['seen_running']
                    a['monitor']=result['monitor']
                    a['identity']=result['identity']
                    a['seen_running']=result['observed_running']
                    if first:
                        a['start_event']=result['monitor'].get('run_event',d.get('state_event',0))
                        if a['kind']=='model':self.job(a['job_id'])['status']='打印中'
                        self._note('已确认打印机启动本次'+('换盘程序。' if a['kind']=='swap' else '模型盘。'))
                    self.data['reason']=result['detail']
                    if result['observed_running']:self.data['phase']='stopping' if a.get('stop_intent') else 'monitoring'
                self.commit(observed)
            if result['decision'] in ('conflict','ambiguous'):
                self._hold(result['detail']);return
            if waiting_fault:
                # Keep terminal evidence, but never swap or issue controls while
                # an alert remains. FAILED is not an automatic refill recovery.
                if result['decision'] == 'failed':
                    self._hold('本盘已失败且设备仍有告警，请处理后人工核对；不会自动换盘。')
                return
            if result['decision'] in ('completed','failed'):
                if receipt and receipt.get('status')=='working':return
                self._finish(stopped=result['decision']=='failed');return
            if receipt and receipt.get('status')=='failed' and not result['observed_running']:
                self._hold('上传或云端发送失败，是否已启动尚待核对；不会自动重发。');return
            if self._hold_if_stop_unconfirmed(a):
                return
            identity=self._identity(d,a) if result['observed_running'] else None
            if status in self.ACTIVE and identity and result['monitor']['stage']!='syncing' and d.get('state_age_ms',1e9)<=15000:
                if a.get('stop_intent') and not a.get('control_id'):
                    self._request(dict(action='stop', device_id=self.data['device_id'], tag=a['tag'], identity=identity), 'control_id')
                pending = a.get('pending_skip')
                if pending:
                    skipped=set(t.get('s_obj',[]))
                    ack=t.get('skip_ack_sequence')==a.get('control_id') and str(t.get('skip_ack_result','')).lower()=='success'
                    if skipped >= set(pending['objects']) or ack:
                        self.commit(lambda: (a.update(skipped=pending['objects']),a.pop('pending_skip',None),self._note('设备已确认跳过零件。')))
                    elif self.clock()-pending['since'] > 20:
                        self._hold('零件跳过尚未得到设备确认，队列暂停以供核对。')
                if status=='PAUSE' and not a.get('stop_intent'):
                    self.data['reason']='当前打印已暂停，可在本页或 Handy 继续打印。'
                return

    def _loop(self):
        while not self.closed.wait(1):
            try:
                self.tick()
            except Exception as exc:
                try:
                    with self.lock:
                        self._hold(str(exc))
                except Exception:
                    self.fatal='队列存储失败，已停止后续调度。请重开插件并核对当前打印。'

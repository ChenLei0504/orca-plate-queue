"""Stage-3 consumer. Reuses the host module/session; never retries a submit.

Receipts acknowledge dispatch only. Printer completion must carry matched,
quiescent terminal evidence. Capabilities alone never authorize advancement.
"""
from queue_domain import validate_standard_material_indices
import copy
import re
from open_bamboo_api import OpenBambooReadOnly, QueueApiError, _string, _number


class OpenBambooCommands(OpenBambooReadOnly):
    OPS = OpenBambooReadOnly.OPS | {'command.submit', 'command.get', 'job.get'}

    def capabilities(self):
        result = super().capabilities()
        raw = self.cap_payload
        sub = raw.get('submission', {})
        ready = (raw.get('command_protocol_revision') == 'stage3-draft-1'
                 and (self.OPS-{'job.get'}).issubset(set(raw.get('operations', [])))
                 and isinstance(sub, dict)
                 and sub.get('idempotency') == 'durable_at_most_once_dispatch'
                 and sub.get('receipt_retention') == 'until_explicit_store_reset'
                 and sub.get('max_pending_per_device') == 1
                 and isinstance(sub.get('scope'), str) and bool(sub['scope'])
                 and result['session_state'] == 'ready')
        if ready:
            _string(sub['scope'], 128)
            if _number(sub.get('max_retained_keys')) < 1:
                raise ValueError('Open Bamboo 接口能力无效。')
        self.caps.update(command_ready=ready, submission_scope=sub.get('scope') if ready else None,
                         command_kinds=[k for k in raw.get('command_kinds', [])
                                        if k in ('print', 'pause', 'resume', 'stop')])
        return copy.deepcopy(self.caps)

    @staticmethod
    def _printer(row):
        out = OpenBambooReadOnly._printer(row)
        # Preserve device availability independently of a retained terminal job.
        out['standard_state'] = row['state']
        out['observed_job'] = OpenBambooReadOnly._observed_job(row.get('job'))
        diameter = row.get('nozzle_diameter')
        if diameter is not None:
            if not 0 < _number(diameter, 2):
                raise ValueError('设备喷嘴规格无效。')
            out['nozzle'] = diameter
        support = row.get('command_support', {})
        if not isinstance(support, dict):
            raise ValueError('Open Bamboo 接口能力无效。')
        for key in ('command_kinds', 'print_options', 'supply_modes'):
            values = support.get(key, [])
            if not isinstance(values, list) or any(not isinstance(v, str) for v in values):
                raise ValueError('Open Bamboo 接口能力无效。')
        out['command_kinds'] = [k for k in support.get('command_kinds', []) if k in ('print','pause','resume','stop')]
        # 'none' means user-confirmed no automatic loading, not G-code certification.
        # Skip remains unsupported. Never infer 'none' from an empty mapping.
        out['supply_modes'] = [k for k in support.get('supply_modes', []) if k in ('ams','external','none')]
        out['supported_options'] = [k for k in support.get('print_options', []) if k in ('bed_leveling','flow_calibration','timelapse')]
        for slot in out['slots']:
            match = re.fullmatch(r'ams-(\d+)-slot-([0-3])', slot['id'])
            if match:
                slot['id'] = f'ams/{int(match[1])}/tray/{int(match[2])}'
            if slot['kind'] == 'external':
                # External spool metadata never proves that filament is loaded.
                slot['present'] = None
        job = row.get('job') or {}
        out['standard_job_id'] = _string(job['job_id'],128) if job.get('job_id') else ''
        return out

    def _raw(self):
        out = super()._raw()
        ready = self.caps.get('command_ready', False)
        out.update(standard_api=True, submission_scope=self.caps.get('submission_scope'),
                   can_submit=ready, read_only=not ready, material_mapping_ready=ready)
        if ready:
            out['refresh_error'] = 'Open Bamboo 正式指令接口已连接；仅凭发送回执不会自动进入下一盘。'
        return out

    def _scope(self, scope):
        self.refresh()
        self.snapshot()
        if not self.caps.get('command_ready'):
            raise QueueApiError('not_supported')
        if _string(scope,128) != self.caps.get('submission_scope'):
            raise QueueApiError('submission_scope_changed')

    @staticmethod
    def _color(value):
        if not isinstance(value,str):
            raise ValueError('正式接口要求完整的耗材颜色，请重新切片或配置。')
        value = value.lstrip('#')
        if not re.fullmatch(r'[0-9A-Fa-f]{6}(?:[0-9A-Fa-f]{2})?',value):
            raise ValueError('正式接口要求完整的耗材颜色，请重新切片或配置。')
        return '#'+value.upper()

    def _print(self, request, device):
        if request.get('supply') == 'none':
            return self._none_print(request, device)
        mapping, detail = request.get('ams_mapping'), request.get('ams_mapping_info')
        if not isinstance(mapping,list) or not isinstance(detail,list) or len(mapping)!=len(detail) or not 1<=len(mapping)<=128:
            raise ValueError('耗材映射无效。')
        if type(request.get('use_ams')) is not bool:
            raise ValueError('耗材映射无效。')
        supply = 'ams' if request['use_ams'] else 'external'
        slots = {s['id']:s for s in device['slots']}
        materials=[]
        for index,(slot,row) in enumerate(zip(mapping,detail)):
            if type(slot) is not int or not -1<=slot<=63 or not isinstance(row,dict) or row.get('ams')!=slot:
                raise ValueError('耗材映射无效。')
            if not row.get('filamentType'):
                if slot!=-1 or any(row.get(k) not in (None,'') for k in ('filamentId','sourceColor','targetColor')): raise ValueError('耗材映射无效。')
                continue
            slot_id=f'ams/{slot//4}/tray/{slot%4}' if supply=='ams' else 'external'
            live=slots.get(slot_id)
            if (supply=='ams' and slot<0) or (supply=='external' and slot!=-1) or not live or live['kind']!=supply:
                raise ValueError('所选耗材槽已变化、无料，或与供料方式不符。')
            if supply=='ams' and live.get('present') is not True:
                raise ValueError('尚未确认所选耗材是否在位，请刷新打印机完整状态。')
            if live['type'].upper()!=row['filamentType'].upper() or self._color(live['color'])!=self._color(row.get('targetColor')):
                raise ValueError('所选耗材槽已变化、无料，或与供料方式不符。')
            materials.append(dict(source_filament_id=str(index),
                slot_id=f'ams-{slot//4}-slot-{slot%4}' if supply=='ams' else 'external',
                type=_string(row['filamentType'],64),profile_id=_string(row.get('filamentId',''),128,True),
                source_color=self._color(row.get('sourceColor')),target_color=self._color(row.get('targetColor'))))
        if not materials or request.get('motion_only'):
            raise QueueApiError('not_supported')
        # source IDs are the original zero-based indices, never enumerate the used list.
        validate_standard_material_indices([str(int(m['source_filament_id'])+1) for m in materials], len(mapping))
        if supply not in device['supply_modes']:
            raise QueueApiError('not_supported')
        options=request.get('options',{})
        if set(options)!={'bed_leveling','flow_calibration','timelapse'} or any(type(v) is not bool for v in options.values()):
            raise ValueError('打印设置格式错误。')
        if any(v and k not in device['supported_options'] for k,v in options.items()):
            raise QueueApiError('not_supported')
        digest=request.get('sha256','');plate=request.get('plate')
        if not re.fullmatch(r'[0-9a-f]{64}',digest) or type(plate) is not int or not 1<=plate<=1024:
            raise ValueError('切片文件参数无效。')
        return dict(kind='print',device_id=device['id'],payload=dict(
            file=dict(path=_string(request['path'],32767),sha256=digest,plate_index=plate),
            task_tag=_string(request['tag'],128),supply=supply,materials=materials,options=copy.deepcopy(options)))

    def _none_print(self, request, device):
        if 'none' not in device['supply_modes']:
            raise QueueApiError('not_supported')
        if device['model'] != 'N2S' or request.get('task_role') != 'swap':
            raise ValueError('无需自动进料仅用于本机 A1 换盘任务。')
        digest=request.get('sha256','');plate=request.get('plate')
        if not isinstance(digest,str) or not re.fullmatch(r'[0-9a-f]{64}',digest) or type(plate) is not int or not 1<=plate<=1024:
            raise ValueError('切片文件参数无效。')
        if request.get('no_auto_feed_confirmed_sha256') != digest:
            raise ValueError('请确认所选换盘文件适合当前打印机及换盘机构。')
        options=request.get('options')
        if (request.get('use_ams') is not False or request.get('ams_mapping') != [] or request.get('ams_mapping_info') != []
                or not isinstance(options,dict) or set(options)!={'bed_leveling','flow_calibration','timelapse'}
                or any(v is not False for v in options.values())):
            raise ValueError('无需自动进料必须使用空耗材映射，并关闭调平、校准和延时摄影。')
        # Confirmation is bound locally to frozen file bytes, not a new native payload flag.
        return dict(kind='print',device_id=device['id'],payload=dict(
            file=dict(path=_string(request['path'],32767),sha256=digest,plate_index=plate),
            task_tag=_string(request['tag'],128),supply='none',materials=[],options=copy.deepcopy(options)))

    @staticmethod
    def _receipt(raw, scope, key, device, kind):
        if any(raw.get(k)!=v for k,v in dict(submission_scope=scope,idempotency_key=key,device_id=device,kind=kind).items()):
            raise ValueError('正式接口回执与原任务不匹配。')
        if raw.get('state') not in ('accepted','working','succeeded','failed','cancelled','unknown') or raw.get('dispatch') not in ('not_sent','may_have_been_sent','confirmed'):
            raise ValueError('正式接口回执状态无效。')
        return dict(submission_scope=scope,idempotency_key=key,device_id=device,kind=kind,
                    command_id=_string(raw.get('command_id'),128),job_id=_string(raw.get('job_id'),128),
                    state=raw['state'],dispatch=raw['dispatch'])

    def command(self, request):
        with self.lock:
            action=request.get('action')
            if action not in ('submit','pause','resume','stop'):
                raise QueueApiError('not_supported')
            scope=request.get('submission_scope')
            self._scope(scope)
            key=_string(request.get('request_id'),128)
            if not re.fullmatch(r'[A-Za-z0-9._:-]{16,128}',key):
                raise ValueError('正式接口提交标识无效。')
            device=self.rows.get(request.get('device_id'))
            if not device or not device['online'] or device['state_age_ms']>15000:
                raise QueueApiError('device_unavailable')
            kind='print' if action=='submit' else action
            if kind not in self.caps['command_kinds'] or kind not in device['command_kinds']:
                raise QueueApiError('not_supported')
            if kind=='print':
                command=self._print(request,device)
            else:
                jid=_string(request.get('expected_job_id'),128)
                # Do not trust receipt-based binds_job in v2.5.11. Require a
                # correlated, current printer snapshot before any control.
                if device.get('standard_job_id')!=jid or device['telemetry'].get('gcode_state') not in ('RUNNING','PAUSE','PREPARE','SLICING'):
                    raise QueueApiError('job_mismatch')
                command=dict(kind=kind,device_id=device['id'],expected_job_id=jid)
            raw=self._request('command.submit',dict(submission_scope=scope,idempotency_key=key,command=command))
            self._receipt(raw,scope,key,device['id'],kind)
            # No retry here, even if acknowledgement decoding failed.
            return 0

    def observe_printer_task(self, binding):
        """Device evidence is independent of command.get/job.get receipts."""
        with self.lock:
            self._scope(binding['submission_scope'])
            raw=self._raw()
            device=next((d for d in raw['devices'] if d['id']==binding['device_id']),None)
            if device is None:raise QueueApiError('device_unavailable')
            return dict(device_id=device['id'],epoch=self.observation_epoch,
                generation=device['connection_generation'],gaps=self.gaps,sequence=self.event_sequence,
                history_floor=self.events[0]['sequence'] if self.events else self.event_sequence+1,
                history_complete=not self.event_backlog,
                fresh=device['online'] is True and device['state_age_ms']<=15000,
                device_state=device['standard_state'],job=copy.deepcopy(device.get('observed_job')),
                events=[dict(sequence=e['sequence'],generation=e.get('generation',''),
                             source=e.get('source'),job=copy.deepcopy(e.get('job')))
                        for e in self.events if e['device_id']==device['id'] and e['kind'] in ('job.state','printer.status')])

    def observe_submission(self, binding):
        with self.lock:
            scope=binding['submission_scope'];key=binding['request_id'];device=binding['device_id']
            self._scope(scope)
            observation_context = (self.instance, self.epoch, self.revision)
            rec=self._receipt(self._request('command.get',dict(submission_scope=scope,idempotency_key=key)),scope,key,device,'print')
            try:
                if 'job.get' not in self.cap_payload.get('operations',[]):raise QueueApiError('not_supported')
                raw=self._request('job.get',dict(submission_scope=scope,device_id=device,job_id=rec['job_id']))
            except QueueApiError as exc:
                if exc.code!='not_supported':raise
                # Only lack of lifecycle support is optional. Transport/session
                # errors, wrong identities and unknown outcomes are not ignored.
                raw=dict(submission_scope=scope,job=dict(job_id=rec['job_id'],device_id=device,
                    task_tag=binding['tag'],state='pending',terminal=None))
            job=raw.get('job')
            if raw.get('submission_scope')!=scope or not isinstance(job,dict) or job.get('job_id')!=rec['job_id'] or job.get('device_id')!=device or job.get('task_tag')!=binding['tag']:
                raise ValueError('正式接口回执与原任务不匹配。')
            allowed={'pending','preparing','printing','paused','completed','failed','cancelled','unknown'}
            if job.get('state') not in allowed:raise ValueError('正式接口回执状态无效。')
            # Whitelist fields: arbitrary native payloads are never persisted.
            safe={k:job.get(k) for k in ('job_id','device_id','task_tag','state')}
            # Printer task identity is distinct from the dispatch receipt id.
            for field in ('job_key','started_at'):
                value=job.get(field)
                safe[field]=None if value is None else _string(value,128,True)
            terminal=job.get('terminal')
            if terminal is not None and not isinstance(terminal,dict):
                raise ValueError('正式接口回执状态无效。')
            safe['terminal']=None
            if isinstance(terminal,dict):
                safe['terminal']={k:terminal.get(k) for k in ('state','error_code','observed_at','source','correlation','connection_generation','quiescent')}
                # Upstream c6291e3 uses g<N> in snapshots/events, but
                # connection-<N> in terminal evidence, both from conn_seq.
                # Only this exact uint64 spelling is an alias; retain the
                # reported value for diagnostics and keep different counters distinct.
                reported=terminal.get('connection_generation')
                match=re.fullmatch(r'connection-(0|[1-9][0-9]{0,19})',reported) if isinstance(reported,str) else None
                if match and int(match[1]) <= 18446744073709551615:
                    safe['terminal']['reported_connection_generation']=reported
                    safe['terminal']['connection_generation']='g'+match[1]
            if safe['terminal'] is not None:
                # The queue's subsequent snapshot must be read AFTER job.get,
                # not the pre-query half-second cache. Revalidate the session
                # as well: a library restart discards live completion evidence.
                self._scope(scope)
                if observation_context != (self.instance, self.epoch, self.revision):
                    raise QueueApiError('session_changed')
            return dict(receipt=rec,job=safe)

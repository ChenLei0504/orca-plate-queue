"""Fake C allocator/host only. No networking DLL or physical printer is used."""
import copy
import ctypes
import json
import types
import unittest
from unittest.mock import patch
from open_bamboo_api import OpenBambooReadOnly, QueueApiError
from native_connection import NativeQueueBridge
from printer_connection import PrinterConnection
import native_connection

class Function:
    def __init__(self, fn): self.fn=fn
    def __call__(self,*args): return self.fn(*args)

class Host:
    def __init__(self):
        self.requests=[];self.buffers={};self.frees=0;self.epoch='session1';self.revision='cap1';self.instance='instance1'
        self.cursor='e1';self.watch=[];self.opens=0;self.event_batches=[];self.error=None;self.mutate=None;self.session='ready'
        self.max_devices=32
        self.inventory=[dict(device_id='a1',name='测试 A1',model='A1'),dict(device_id='p1',name='P1S',model='P1S')]
        self.printers={x['device_id']:dict(**x,online=True,connection_generation='g1',status_age_ms=40,state='busy',
            job=dict(job_key='opaque-job',task_tag='fixture',origin='unknown',state='printing',progress_percent=42),
            slots=[dict(slot_id='ams-0-slot-3',source='ams',type='PETG',color='#FAFAFAFF',present=None)],
            commands=[],print_options=[],temperature=dict(nozzle_c=222,bed_c=70)) for x in self.inventory}
        self.obn_queue_call_v1=Function(self.call);self.obn_queue_free_v1=Function(self.free)
    def result(self,r):
        op=r['op']
        if op=='capabilities':return dict(api_versions=[1],operations=sorted(OpenBambooReadOnly.OPS),command_kinds=[],session_state=self.session,limits=dict(max_devices_per_client=self.max_devices,poll_min_interval_ms=500))
        if op=='client.open':self.opens+=1;return dict(client_id='client'+str(self.opens),lease_seconds=120)
        if op=='client.close':return dict(closed=True)
        if op=='devices.list':return dict(devices=copy.deepcopy(self.inventory))
        if op in ('watch.set','snapshot.get'):
            ids=r['params']['device_ids']
            if op=='watch.set':self.watch=ids
            result=dict(cursor=self.cursor,printers=[copy.deepcopy(self.printers[i]) for i in ids])
            if op=='watch.set':result['device_ids']=ids
            return result
        if op=='events.poll':return self.event_batches.pop(0) if self.event_batches else dict(next_cursor=self.cursor,has_more=False,events=[])
        raise AssertionError('Unexpected op '+op)
    def call(self,payload,size,pointer,length):
        self.assert_size=(len(payload)==size);r=json.loads(payload);self.requests.append(r)
        reply=dict(api=1,request_id=r['request_id'],op=r['op'],instance_id=self.instance,session_epoch=self.epoch,capabilities_revision=self.revision,ok=True)
        if self.error and self.error[0]==r['op']:
            code=self.error[1];self.error=None;reply.update(ok=False,error=dict(code=code,retryable=code=='busy',message='DO NOT SHOW TOKEN private'))
        else:reply['result']=self.result(r)
        raw=json.dumps(reply,ensure_ascii=False).encode('utf8')
        if self.mutate:raw=self.mutate(raw)
        buffer=ctypes.create_string_buffer(raw);address=ctypes.addressof(buffer);self.buffers[address]=buffer
        ctypes.cast(pointer,ctypes.POINTER(ctypes.c_void_p))[0]=address
        ctypes.cast(length,ctypes.POINTER(ctypes.c_uint32))[0]=len(raw)
        return 0
    def free(self,pointer):
        del self.buffers[pointer.value];self.frees+=1
    def event(self,kind='job.state',device='a1',cursor='e2',**extra):
        data=dict(device_id=device,job=dict(state='completed'),evidence='printer_report')
        return dict(kind=kind,cursor=cursor,session_epoch=self.epoch,capabilities_revision=self.revision,data=data,**extra)

class OpenBambooApiTests(unittest.TestCase):
    def setUp(self):
        self.host=Host();self.now=100.;self.api=OpenBambooReadOnly(self.host,clock=lambda:self.now)
    def advance(self):self.now+=1
    def tearDown(self):
        self.api.close();self.assertEqual(self.host.buffers,{})
    def test_json_integer_values_accept_equivalent_decimal_representation(self):
        def decimals(raw):
            value=json.loads(raw);value['api']=1.0
            if value['op']=='capabilities':value['result']['limits']['max_devices_per_client']=32.0
            return json.dumps(value).encode()
        self.host.mutate=decimals
        self.assertTrue(self.api.snapshot()['available'])
        self.host.mutate=None

    def test_response_buffer_size_is_checked_before_read_and_still_freed(self):
        original=self.host.call
        def oversized(payload,size,pointer,length):
            result=original(payload,size,pointer,length)
            ctypes.cast(length,ctypes.POINTER(ctypes.c_uint32))[0]=2097153
            return result
        self.api.call.fn=oversized
        with self.assertRaises(ValueError):self.api.capabilities()
        self.assertEqual(self.host.frees,1)
        self.assertFalse(self.host.buffers)

    def test_native_failure_with_allocated_buffer_is_freed(self):
        original=self.host.call
        def failure(*args):original(*args);return -3
        self.api.call.fn=failure
        with self.assertRaises(QueueApiError):self.api.capabilities()
        self.assertEqual(self.host.frees,1)

    def test_session_changed_error_invalidates_old_snapshot_before_retry(self):
        self.api.snapshot();self.host.error=('devices.list','session_changed');self.advance()
        with self.assertRaises(QueueApiError):self.api.snapshot()
        self.assertEqual(self.api.rows,{})
        self.advance();self.api.snapshot()
        self.assertEqual(sum(r['op']=='watch.set' for r in self.host.requests),2)

    def test_multiple_printers_materials_and_unknown_fields(self):
        raw=self.api.snapshot();self.assertFalse(raw['can_submit']);self.assertTrue(raw['read_only']);self.assertEqual(len(raw['devices']),2)
        row=raw['devices'][0];self.assertEqual(row['telemetry']['gcode_state'],'RUNNING');self.assertEqual(row['telemetry']['mc_percent'],42)
        self.assertEqual(row['slots'][0]['id'],'ams-0-slot-3');self.assertEqual(row['slots'][0]['label'],'AMS 1 / 4')
        self.assertIsNone(row['slots'][0]['present']);self.assertIsNone(row['nozzle']);self.assertNotIn('task_id',row['telemetry']);self.assertNotIn('monitor_epoch',row)
        validated=PrinterConnection(None,provider=self.api).snapshot();self.assertTrue(validated['available']);self.assertTrue(validated['read_only']);self.assertFalse(validated['can_submit'])
        self.assertEqual(self.host.frees,len(self.host.requests))
    def test_client_and_watch_are_not_recreated_on_every_poll(self):
        self.api.snapshot();self.advance();self.api.snapshot();self.advance();self.api.snapshot()
        self.assertEqual(self.host.opens,1);self.assertEqual(sum(r['op']=='watch.set' for r in self.host.requests),1)
        self.assertTrue(any(r['op']=='events.poll' for r in self.host.requests))
    def test_throttling_keeps_cached_status_age_growing(self):
        self.api.snapshot();count=len(self.host.requests);self.now+=.2
        row=self.api.snapshot()['devices'][0];self.assertGreaterEqual(row['age_ms'],239)
        self.assertEqual(len(self.host.requests),count)
    def test_commands_always_block_even_if_upstream_adds_support(self):
        self.api.snapshot();before=len(self.host.requests)
        for action in ['submit','stop','pause','resume','skip','cancel_submit']:
            with self.assertRaises(QueueApiError):self.api.command(dict(action=action))
        with self.assertRaises(QueueApiError):self.api._request('command.submit')
        self.assertEqual(len(self.host.requests),before)
    def test_snapshot_does_not_skip_events_arriving_between_poll_and_snapshot(self):
        self.api.snapshot();self.host.cursor='e99'
        self.host.event_batches=[dict(next_cursor='e2',has_more=True,events=[self.host.event()]),dict(next_cursor='e3',has_more=False,events=[self.host.event(cursor='e3')])]
        self.advance();self.api.snapshot();self.assertEqual(self.api.cursor,'e2')
        self.advance();self.api.snapshot()
        polls=[r for r in self.host.requests if r['op']=='events.poll'];self.assertEqual(polls[-1]['params']['cursor'],'e2');self.assertEqual(len(self.api.events),2)
        self.assertFalse(self.api.snapshot()['devices'][0].get('task_events'))
    def test_cursor_expiry_records_gap_and_takes_atomic_snapshot(self):
        self.api.snapshot();self.host.cursor='e9';self.host.error=('events.poll','cursor_expired');self.advance()
        raw=self.api.snapshot();self.assertEqual(self.api.cursor,'e9');self.assertEqual(raw['observation']['history_gaps'],1)
        self.assertEqual(self.api.events,[])
    def test_busy_does_not_trigger_a_retry_loop(self):
        self.api.snapshot();self.host.error=('events.poll','busy');self.advance();self.api.snapshot()
        count=len(self.host.requests);self.api.snapshot();self.assertEqual(len(self.host.requests),count)
    def test_session_change_purges_rows_and_resubscribes_without_second_client(self):
        self.api.snapshot();self.host.epoch='session2';self.host.inventory=[self.host.inventory[1]];self.advance()
        raw=self.api.snapshot();self.assertEqual([r['id'] for r in raw['devices']],['p1']);self.assertEqual(self.host.opens,1)
        self.assertEqual(self.host.requests[-1]['session_epoch'],'session2')
    def test_revision_change_refreshes_capabilities_and_watch(self):
        self.api.snapshot();self.host.revision='cap2';self.advance();self.api.snapshot()
        self.assertEqual(sum(r['op']=='watch.set' for r in self.host.requests),2)
    def test_instance_change_opens_new_client(self):
        self.api.snapshot();self.host.instance='instance2';self.advance();self.api.snapshot();self.assertEqual(self.host.opens,2)
    def test_lease_expiry_clears_state_and_recovers_on_next_poll(self):
        self.api.snapshot();self.host.error=('devices.list','client_expired');self.advance()
        with self.assertRaises(QueueApiError):self.api.snapshot()
        self.assertEqual(self.api.rows,{});self.advance();self.api.snapshot();self.assertEqual(self.host.opens,2)
    def test_malformed_responses_are_freed_once(self):
        for raw in [b'{bad',b'{}\0',b'\xff',b'{"x":1,"x":2}',b'{"x":NaN}']:
            self.host.mutate=lambda _,raw=raw:raw
            before=self.host.frees
            with self.assertRaises((ValueError,UnicodeError)):self.api.capabilities()
            self.assertEqual(self.host.frees,before+1);self.assertFalse(self.host.buffers)
        self.host.mutate=None
    def test_mismatched_request_id_rejected_and_freed(self):
        def mutate(raw):
            data=json.loads(raw);data['request_id']='wrong';return json.dumps(data).encode()
        self.host.mutate=mutate
        with self.assertRaises(ValueError):self.api.capabilities()
        self.assertEqual(self.host.frees,1)
        self.host.mutate=None
    def test_capacity_is_reported_without_silent_device_truncation(self):
        self.host.max_devices=1
        with self.assertRaises(QueueApiError) as error:self.api.snapshot()
        self.assertEqual(error.exception.code,'capacity_exceeded');self.assertEqual(self.api.rows,{})
    def test_removed_printer_and_connection_generation_update(self):
        self.api.snapshot();self.host.inventory.pop();self.host.printers['a1']['connection_generation']='g2';self.advance()
        raw=self.api.snapshot();self.assertEqual(len(raw['devices']),1);self.assertEqual(raw['devices'][0]['connection_generation'],'g2')
    def test_unknown_event_advances_cursor_without_native_data_leak(self):
        self.api.snapshot();self.host.event_batches=[dict(next_cursor='e2',has_more=False,events=[self.host.event(kind='future.event')])];self.advance();self.api.snapshot()
        self.assertEqual(self.api.cursor,'e2');self.assertEqual(self.api.events,[])
    def test_foreign_device_event_is_rejected(self):
        self.api.snapshot();self.host.event_batches=[dict(next_cursor='e2',has_more=False,events=[self.host.event(device='foreign')])];self.advance()
        with self.assertRaises(ValueError):self.api.snapshot()
        self.assertEqual(self.api.rows,{})
    def test_native_errors_do_not_expose_arbitrary_details(self):
        self.host.error=('capabilities','internal_error')
        with self.assertRaises(QueueApiError) as error:self.api.snapshot()
        self.assertNotIn('private',str(error.exception));self.assertNotIn('TOKEN',str(error.exception))
    def test_signed_out_is_not_reported_as_connected(self):
        self.host.session='signed_out';raw=self.api.snapshot();self.assertFalse(raw['available']);self.assertTrue(raw['read_only']);self.assertTrue(all(not r['cloud_connected'] for r in raw['devices']))
    def test_close_is_idempotent_and_blocks_reopening(self):
        self.api.snapshot();self.api.close();self.api.close()
        self.assertEqual(sum(r['op']=='client.close' for r in self.host.requests),1)
        with self.assertRaises(QueueApiError):self.api.snapshot()
    def test_printer_connection_closes_observation_client(self):
        self.api.snapshot();connection=PrinterConnection(None,provider=self.api);connection.close();self.assertTrue(self.api.closed)

class ApiDiscoveryTests(unittest.TestCase):
    def test_bind_only_loaded_module_and_no_command_exports_required(self):
        host=Host();kernel=types.SimpleNamespace(GetModuleHandleW=Function(lambda name:1 if name=='OrcaSlicer.dll' else 2 if name=='bambu_networking.dll' else 0))
        with patch.object(native_connection,'os',types.SimpleNamespace(name='nt')),patch.object(ctypes,'WinDLL',return_value=kernel),patch.object(ctypes,'CDLL',return_value=host) as loader:
            bridge=NativeQueueBridge();raw=bridge.snapshot();self.assertTrue(raw['read_only']);loader.assert_called_once_with('',handle=2)
            with self.assertRaises(QueueApiError):bridge.command(dict(action='submit'))
            bridge.close();self.assertFalse(host.buffers)
    def test_existing_attached_legacy_bridge_remains_selected(self):
        host=Host();payload=json.dumps(dict(attached=True)).encode()+b'\0'
        def old_snapshot(buf,capacity):
            if buf is not None:ctypes.memmove(buf,payload,len(payload))
            return len(payload)
        host.obn_queue_abi_version_v1=Function(lambda:1);host.obn_queue_snapshot_v1=Function(old_snapshot);host.obn_queue_refresh_v1=Function(lambda:0);host.obn_queue_command_v1=Function(lambda *args:0)
        kernel=types.SimpleNamespace(GetModuleHandleW=Function(lambda name:1 if name=='OrcaSlicer.dll' else 2 if name=='bambu_networking.dll' else 0))
        with patch.object(native_connection,'os',types.SimpleNamespace(name='nt')),patch.object(ctypes,'WinDLL',return_value=kernel),patch.object(ctypes,'CDLL',return_value=host):
            bridge=NativeQueueBridge();self.assertIs(bridge._load(),host);self.assertIsNone(bridge._readonly);self.assertEqual(host.requests,[])

if __name__=='__main__':unittest.main()

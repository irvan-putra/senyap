"""Offline tests for the JSON-RPC client plumbing, without a real server."""

import itertools
import json
import os
import sys
import stat
import tempfile
import threading
import unittest
from queue import Queue
from unittest import mock

from deltachat_rpc_client import rpc as rpc_module
from deltachat_rpc_client.rpc import JsonRpcError, Rpc, RpcMethod


class FakeRpcState:
    """The subset of Rpc state that RpcMethod needs."""

    def __init__(self):
        self.id_iterator = itertools.count(start=1)
        self.request_results = {}
        self.request_queue = Queue()
        self.request_queue_closed = False

    def _fail_request(self, request_id):
        Rpc._fail_request(self, request_id)


class FakeStream:
    def __init__(self, lines=(), write_error=None):
        self.lines = list(lines)
        self.written = []
        self.write_error = write_error

    def readline(self):
        if self.lines:
            return self.lines.pop(0)
        return b""

    def write(self, data):
        if self.write_error:
            raise self.write_error
        self.written.append(data)

    def flush(self):
        pass

    def close(self):
        pass


class FakeProcess:
    def __init__(self, stdout_lines=(), write_error=None):
        self.stdout = FakeStream(stdout_lines)
        self.stdin = FakeStream(write_error=write_error)
        self.stderr = FakeStream([b"boom"])


def answer(rpc_state, result):
    """Answer the single queued request with a result, as the reader loop would."""
    request = rpc_state.request_queue.get_nowait()
    rpc_state.request_results[request["id"]].put({"result": result, "id": request["id"]})
    return request


class RpcMethodTests(unittest.TestCase):
    def setUp(self):
        self.state = FakeRpcState()
        self.method = RpcMethod(self.state, "get_system_info")

    def test_call_returns_result(self):
        future = self.method.future(1, 2)
        request = answer(self.state, {"version": "2.69.0"})
        self.assertEqual(request["method"], "get_system_info")
        self.assertEqual(request["params"], (1, 2))
        self.assertEqual(request["jsonrpc"], "2.0")
        self.assertEqual(future(), {"version": "2.69.0"})

    def test_call_synchronously(self):
        def answer_later():
            while self.state.request_queue.empty():
                pass
            answer(self.state, "ok")

        thread = threading.Thread(target=answer_later)
        thread.start()
        self.assertEqual(self.method("x"), "ok")
        thread.join()

    def test_error_response_raises(self):
        future = self.method.future()
        request = self.state.request_queue.get_nowait()
        self.state.request_results[request["id"]].put(
            {"error": {"code": -1, "message": "bad"}, "id": request["id"]}
        )
        with self.assertRaises(JsonRpcError):
            future()

    def test_closed_queue_fails_request(self):
        self.state.request_queue_closed = True
        with self.assertRaises(JsonRpcError):
            self.method()

    def test_getattr_returns_method(self):
        method = Rpc().__getattr__("some_method")
        self.assertIsInstance(method, RpcMethod)
        self.assertEqual(method.name, "some_method")


class RpcLoopTests(unittest.TestCase):
    def make_rpc(self, stdout_lines=(), write_error=None):
        rpc = Rpc()
        rpc.process = FakeProcess(stdout_lines, write_error)
        rpc.id_iterator = itertools.count(start=1)
        rpc.event_queues = {}
        rpc.request_results = {}
        rpc.request_queue = Queue()
        rpc.request_queue_closed = False
        rpc.closing = False
        return rpc

    def test_reader_loop_answers_and_warns(self):
        rpc = self.make_rpc(
            [
                json.dumps({"id": 1, "result": "done"}).encode() + b"\n",
                json.dumps({"result": "no id"}).encode() + b"\n",
            ]
        )
        queue = Queue()
        rpc.request_results[1] = queue
        with self.assertLogs("deltachat_rpc_client.rpc", level="WARNING") as logs:
            rpc.reader_loop()
        self.assertEqual(queue.get_nowait(), {"id": 1, "result": "done"})
        self.assertIn("without ID", "\n".join(logs.output))
        self.assertTrue(rpc.request_queue_closed)
        self.assertEqual(rpc.request_results, {})

    def test_reader_loop_fails_pending_requests_on_eof(self):
        rpc = self.make_rpc()
        queue = Queue()
        rpc.request_results[2] = queue
        rpc.reader_loop()
        self.assertEqual(queue.get_nowait()["error"]["message"], "RPC server closed")

    def test_reader_loop_logs_exceptions(self):
        rpc = self.make_rpc([b"not json\n"])
        with self.assertLogs("deltachat_rpc_client.rpc", level="ERROR"):
            rpc.reader_loop()
        self.assertTrue(rpc.request_queue_closed)

    def test_writer_loop_writes_and_logs_errors(self):
        rpc = self.make_rpc()
        rpc.request_queue.put({"id": 1})
        rpc.request_queue.put(None)
        rpc.writer_loop()
        self.assertEqual(json.loads(rpc.process.stdin.written[0]), {"id": 1})

        broken = self.make_rpc(write_error=BrokenPipeError("gone"))
        broken.request_queue.put({"id": 1})
        with self.assertLogs("deltachat_rpc_client.rpc", level="ERROR"):
            broken.writer_loop()

    def test_events_loop_distributes_events(self):
        rpc = self.make_rpc()
        batches = [
            [
                {"contextId": 1, "event": {"kind": "Info"}},
                {"contextId": 1, "event": {"kind": "IncomingMsg"}},
            ],
            [],
        ]
        rpc.get_next_event_batch = lambda: batches.pop(0)
        rpc.events_loop()
        queue = rpc.get_queue(1)
        self.assertEqual(queue.get_nowait(), {"kind": "Info"})
        self.assertEqual(queue.get_nowait(), {"kind": "IncomingMsg"})

    def test_events_loop_stops_when_closing(self):
        rpc = self.make_rpc()
        batches = [[{"contextId": 1, "event": {"kind": "Info"}}], [{"contextId": 1, "event": {"kind": "More"}}]]
        rpc.get_next_event_batch = lambda: batches.pop(0)
        rpc.closing = True
        rpc.events_loop()
        self.assertEqual(len(batches), 1)
        self.assertEqual(rpc.get_queue(1).get_nowait(), {"kind": "Info"})

    def test_events_loop_logs_exceptions(self):
        rpc = self.make_rpc()

        def boom():
            raise RuntimeError("batch failed")

        rpc.get_next_event_batch = boom
        with self.assertLogs("deltachat_rpc_client.rpc", level="ERROR"):
            rpc.events_loop()

    def test_wait_and_clear_events(self):
        rpc = self.make_rpc()
        rpc.get_queue(1).put({"kind": "Info"})
        rpc.get_queue(1).put({"kind": "Info2"})
        self.assertEqual(rpc.wait_for_event(1), {"kind": "Info"})
        rpc.clear_all_events(1)
        self.assertTrue(rpc.get_queue(1).empty())

    def test_fail_request_ignores_unknown_ids(self):
        rpc = self.make_rpc()
        rpc._fail_request(99)
        self.assertEqual(rpc.request_results, {})

    def test_accounts_dir_becomes_env(self):
        rpc = Rpc(accounts_dir="/tmp/accounts")
        self.assertEqual(rpc._kwargs["env"]["DC_ACCOUNTS_PATH"], "/tmp/accounts")
        self.assertEqual(os.environ.get("DC_ACCOUNTS_PATH"), None)

    def test_close_suppresses_errors_and_shuts_loops(self):
        rpc = self.make_rpc()
        joined = []

        class Thread:
            def join(self):
                joined.append(True)

        rpc.events_thread = Thread()
        rpc.reader_thread = Thread()
        rpc.writer_thread = Thread()

        def failing():
            raise JsonRpcError("already gone")

        rpc.stop_io_for_all_accounts = failing
        rpc.close()
        self.assertTrue(rpc.closing)
        self.assertEqual(len(joined), 4)  # events, then reader, writer and events again


class RpcStartupFailure(unittest.TestCase):
    def test_start_reports_server_stderr(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = os.path.join(tmp, "fake-rpc-server")
            with open(script, "w") as f:
                f.write("#!/bin/sh\necho 'cannot open accounts' >&2\nexit 1\n")
            os.chmod(script, os.stat(script).st_mode | stat.S_IEXEC)
            rpc = Rpc(rpc_server_path=script)
            with self.assertRaises(JsonRpcError) as ctx:
                rpc.start()
            self.assertIn("cannot open accounts", str(ctx.exception))


    def test_start_without_server_stderr_says_the_check_failed(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = os.path.join(tmp, "fake-rpc-server")
            with open(script, "w") as f:
                f.write("#!/bin/sh\nexit 1\n")
            os.chmod(script, os.stat(script).st_mode | stat.S_IEXEC)
            rpc = Rpc(rpc_server_path=script)
            with self.assertRaises(JsonRpcError) as ctx:
                rpc.start()
            self.assertIn("startup check failed", str(ctx.exception))

    def test_before_python_3_11_the_server_gets_its_own_process_group(self):
        rpc = Rpc(rpc_server_path="/bin/true")
        with mock.patch.object(sys, "version_info", (3, 10, 0)), \
                mock.patch("subprocess.Popen") as popen, \
                mock.patch.object(rpc, "get_system_info", return_value={}), \
                mock.patch.object(rpc_module, "Thread"):
            rpc.start()
        self.assertIs(popen.call_args.kwargs["preexec_fn"], os.setpgrp)
        self.assertNotIn("process_group", popen.call_args.kwargs)


if __name__ == "__main__":
    unittest.main()

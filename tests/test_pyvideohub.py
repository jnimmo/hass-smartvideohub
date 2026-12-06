import importlib.util
from pathlib import Path
import unittest


MODULE_PATH = (
    Path(__file__).parents[1]
    / "custom_components"
    / "smartvideohub"
    / "pyvideohub.py"
)
SPEC = importlib.util.spec_from_file_location("pyvideohub", MODULE_PATH)
pyvideohub = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(pyvideohub)


class SmartVideoHubCallbackTest(unittest.TestCase):
    def test_callback_can_be_unsubscribed(self):
        client = pyvideohub.SmartVideoHub("127.0.0.1", 9990)
        updates = []

        unsubscribe = client.add_update_callback(
            lambda output_id: updates.append(output_id)
        )
        client._send_update_callback(output_id=14)
        unsubscribe()
        client._send_update_callback(output_id=15)

        self.assertEqual(updates, [14])

    def test_routing_update_notifies_the_changed_output(self):
        client = pyvideohub.SmartVideoHub("127.0.0.1", 9990)
        client.inputs[3] = "IPTV"
        client.initialised.set()
        updates = []
        client.add_update_callback(lambda output_id: updates.append(output_id))

        client.data_received(b"VIDEO OUTPUT ROUTING:\n13 2\n\n")

        self.assertEqual(client.outputs[14]["input"], 3)
        self.assertEqual(client.outputs[14]["input_name"], "IPTV")
        self.assertEqual(updates, [14])


def _prelude():
    text = (
        "PROTOCOL PREAMBLE:\nVersion: 2.8\n\n"
        "VIDEOHUB DEVICE:\nDevice present: true\nFriendly Name: Hub\n"
        "Unique ID: 7C2E0D0A0514\n\n"
        "INPUT LABELS:\n" + "".join(f"{i} In {i + 1}\n" for i in range(40)) + "\n"
        "OUTPUT LABELS:\n" + "".join(f"{i} Out {i + 1}\n" for i in range(40)) + "\n"
        "VIDEO OUTPUT ROUTING:\n"
        + "".join(f"{i} {(i * 7) % 40}\n" for i in range(40))
        + "\nEND PRELUDE:\n\n"
    )
    return text.replace("\n", "\r\n").encode()


class SmartVideoHubChunkedPreludeTest(unittest.TestCase):
    """TCP may split the prelude anywhere; nothing must get lost."""

    def test_prelude_split_at_every_position(self):
        data = _prelude()
        for cut in range(1, len(data), 7):
            client = pyvideohub.SmartVideoHub("127.0.0.1", 9990)
            client.data_received(data[:cut])
            client.data_received(data[cut:])
            self.assertTrue(client.is_initialised)
            self.assertEqual(len(client.inputs), 40)
            self.assertEqual(len(client.outputs), 40)
            for output in client.outputs.values():
                self.assertIn("input", output)
            self.assertEqual(client.get_selected_input(3), 15)

    def test_routing_update_split_mid_line(self):
        client = pyvideohub.SmartVideoHub("127.0.0.1", 9990)
        client.data_received(_prelude())
        client.data_received(b"VIDEO OUTPUT ROUTING:\r\n5 1")
        client.data_received(b"2\r\n\r\n")
        self.assertEqual(client.get_selected_input(6), 13)


class SmartVideoHubProtocolTest(unittest.TestCase):
    PRELUDE = (
        "PROTOCOL PREAMBLE:\nVersion: 1.2\n\n"
        "IDENTITY:\nModel: Blackmagic Streaming Encoder 4K\n"
        "Label: 编码器: CH0\nUnique ID: test-encoder\n\n"
        "NETWORK INTERFACE 0:\nName: Ethernet\n\n"
        "STREAM SETTINGS:\nCurrent Platform: Custom URL H.264\n"
        "Current URL: rtmp://example.invalid/live\n"
        "Available Custom Platforms: local\nStream Key: test-key\n\n"
        "STREAM STATE:\nStatus: Idle\nBitrate: 185899\n\n"
        "END PRELUDE:\n\n"
    ).encode("utf-8")

    def assert_encoder(self, client):
        self.assertTrue(client.initialised.is_set())
        self.assertEqual(client.model, pyvideohub.MODEL_STREAMING)
        self.assertEqual(client.name, "编码器: CH0")
        self.assertEqual(client.attrs["Unique ID"], "test-encoder")
        self.assertEqual(client.stream_set["Current Platform"], "Custom URL H.264")
        self.assertEqual(client.stream_set["Stream Key"], "test-key")
        self.assertEqual(client.stream_state["Status"], "Idle")

    def test_prelude_at_every_tcp_split(self):
        for position in range(len(self.PRELUDE) + 1):
            with self.subTest(position=position):
                client = pyvideohub.SmartVideoHub("127.0.0.1", 9977)
                client.data_received(self.PRELUDE[:position])
                client.data_received(self.PRELUDE[position:])
                self.assert_encoder(client)

    def test_crlf_prelude_one_byte_at_a_time(self):
        client = pyvideohub.SmartVideoHub("127.0.0.1", 9977)
        for byte in self.PRELUDE.replace(b"\n", b"\r\n"):
            client.data_received(bytes([byte]))
        self.assert_encoder(client)

    def test_numbered_unknown_block_does_not_pollute_settings(self):
        client = pyvideohub.SmartVideoHub("127.0.0.1", 9977)
        client.data_received(
            b"STREAM SETTINGS:\nVideo Mode: Auto\n"
            b"NETWORK INTERFACE 0:\nName: Ethernet\n\n"
        )
        self.assertEqual(client.stream_set, {"Video Mode": "Auto"})

    def test_setting_values_keep_colons_and_can_be_cleared(self):
        client = pyvideohub.SmartVideoHub("127.0.0.1", 9977)
        client.data_received(b"STREAM SETTINGS:\nStream Key: prefix: suffix\n\n")
        self.assertEqual(client.stream_set["Stream Key"], "prefix: suffix")
        client.data_received(b"STREAM SETTINGS:\nStream Key: \n\n")
        self.assertEqual(client.stream_set["Stream Key"], "")

    def test_live_updates_survive_fragmentation(self):
        client = pyvideohub.SmartVideoHub("127.0.0.1", 9977)
        client.data_received(self.PRELUDE)
        updates = []
        client.add_update_callback(lambda output_id: updates.append(output_id))
        for chunk in [b"STREAM ST", b"ATE:\nStat", b"us: Streaming\n\n"]:
            client.data_received(chunk)
        self.assertEqual(client.stream_state["Status"], "Streaming")
        self.assertEqual(updates, [0])

    def test_routing_updates_survive_fragmentation(self):
        client = pyvideohub.SmartVideoHub("127.0.0.1", 9990)
        client.inputs[3] = "IPTV"
        client.initialised.set()
        updates = []
        client.add_update_callback(lambda output_id: updates.append(output_id))
        for byte in b"VIDEO OUTPUT ROUTING:\n13 2\n\n":
            client.data_received(bytes([byte]))
        self.assertEqual(client.outputs[14]["input_name"], "IPTV")
        self.assertEqual(updates, [14])

    def test_web_presenter_still_recognized(self):
        client = pyvideohub.SmartVideoHub("127.0.0.1", 9977)
        client.data_received(self.PRELUDE.replace(
            b"Blackmagic Streaming Encoder 4K", b"Blackmagic Web Presenter HD"
        ))
        self.assert_encoder(client)

    def test_reconnected_labels_replace_previous_names(self):
        client = pyvideohub.SmartVideoHub("127.0.0.1", 9990)
        client.data_received(b"INPUT LABELS:\n0 Old source\n\n")
        client.data_received(b"INPUT LABELS:\n0 Renamed source\n\n")
        self.assertEqual(client.get_input_name(1), "Renamed source")
        self.assertEqual(client.filtered_inputs[1], "Renamed source")
        client.data_received(b"INPUT LABELS:\n0 Input 1\n\n")
        self.assertNotIn(1, client.filtered_inputs)

    def test_teranex_still_recognized(self):
        client = pyvideohub.SmartVideoHub("127.0.0.1", 9990)
        client.data_received(b"TERANEX MINI DEVICE:\nLabel: Monitor\nUnique ID: test-teranex\n\nEND PRELUDE:\n\n")
        self.assertEqual(client.model, pyvideohub.MODEL_TERANEX)
        self.assertEqual(client.name, "Monitor")
        self.assertTrue(client.is_initialised)

    def test_reconnect_discards_partial_line_and_block(self):
        client = pyvideohub.SmartVideoHub("127.0.0.1", 9977)
        client.data_received(b"STREAM SETTINGS:\nStream Key: incomplete")
        client.initialised.set()
        client.connection_made(None)
        self.assertFalse(client.initialised.is_set())
        client.data_received(self.PRELUDE)
        self.assert_encoder(client)



class SmartVideoHubReconnectTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import asyncio
        from unittest.mock import patch
        self.loop = asyncio.get_running_loop()
        self.clients = []
        self.servers = []
        self.peers = []
        self.patchers = [
            patch.object(pyvideohub, 'SERVER_RECONNECT_DELAY', 0.01),
            patch.object(pyvideohub, 'SERVER_CONNECT_TIMEOUT', 0.1),
            patch.object(pyvideohub, 'KEEPALIVE_INTERVAL', 3600),
        ]
        for patcher in self.patchers:
            patcher.start()

    async def asyncTearDown(self):
        import asyncio
        pending = []
        for client in self.clients:
            pending.extend(t for t in (client._connect_task, client._keepalive_task) if t)
            client.stop()
        for peer in self.peers:
            peer.close()
        for server in self.servers:
            server.close()
            await server.wait_closed()
        await asyncio.gather(*pending, return_exceptions=True)
        await asyncio.sleep(0)
        for patcher in reversed(self.patchers):
            patcher.stop()

    async def server(self, port=0, status=b'Idle', respond=True):
        import asyncio
        peers = self.peers
        prelude = SmartVideoHubProtocolTest.PRELUDE.replace(b'Status: Idle', b'Status: ' + status)

        class Device(asyncio.Protocol):
            def connection_made(self, transport):
                self.transport = transport
                peers.append(transport)
                transport.write(prelude)

            def data_received(self, data):
                if respond and b'PING:' in data:
                    # The tested Streaming Encoder responds NAK to PING.
                    self.transport.write(b'NAK\n\n')

        server = await self.loop.create_server(Device, '127.0.0.1', port)
        self.servers.append(server)
        return server

    def client(self, port):
        client = pyvideohub.SmartVideoHub('127.0.0.1', port, self.loop)
        self.clients.append(client)
        return client

    async def until(self, predicate):
        import asyncio
        async with asyncio.timeout(2):
            while not predicate():
                await asyncio.sleep(0.001)

    async def test_device_returns_after_multiple_refused_retries(self):
        from unittest.mock import patch
        server = await self.server()
        port = server.sockets[0].getsockname()[1]
        client = self.client(port)
        updates = []
        client.add_update_callback(lambda output_id: updates.append(client.connected))
        client.start()
        await self.until(lambda: client.connected)
        server.close()
        with patch.object(self.loop, 'create_connection', wraps=self.loop.create_connection) as attempts:
            self.peers[0].abort()
            await server.wait_closed()
            await self.until(lambda: attempts.call_count >= 3)
            self.assertFalse(client.connected)
            self.assertFalse(client.is_initialised)
            await self.server(port, status=b'Streaming')
            await self.until(lambda: client.connected)
        self.assertEqual(client.stream_state['Status'], 'Streaming')
        self.assertIn(False, updates)
        self.assertTrue(updates[-1])

    async def test_stop_cancels_pending_retry(self):
        import asyncio
        from unittest.mock import patch
        server = await self.server()
        port = server.sockets[0].getsockname()[1]
        server.close()
        await server.wait_closed()
        client = self.client(port)
        with patch.object(self.loop, 'create_connection', wraps=self.loop.create_connection) as attempts:
            client.start()
            await self.until(lambda: client._reconnect_handle is not None)
            client.stop()
            before = attempts.call_count
            await asyncio.sleep(0.03)
            self.assertEqual(attempts.call_count, before)
            self.assertIsNone(client._reconnect_handle)

    async def test_stop_cancels_inflight_connection_and_connect_is_shared(self):
        import asyncio
        from unittest.mock import AsyncMock, patch
        client = self.client(9990)
        started = asyncio.Event()
        async def blocked(*args, **kwargs):
            started.set()
            await asyncio.Event().wait()
        with patch.object(self.loop, 'create_connection', AsyncMock(side_effect=blocked)):
            task = client.connect()
            self.assertIs(client.connect(), task)
            await started.wait()
            client.stop()
            await asyncio.gather(task, return_exceptions=True)
            self.assertTrue(task.cancelled())
            self.assertIsNone(client._reconnect_handle)

    async def test_connection_timeout_keeps_retrying(self):
        import asyncio
        from unittest.mock import AsyncMock, patch
        client = self.client(9990)
        async def blocked(*args, **kwargs):
            await asyncio.Event().wait()
        with patch.object(pyvideohub, 'SERVER_CONNECT_TIMEOUT', 0.01), patch.object(
            self.loop, 'create_connection', AsyncMock(side_effect=blocked)
        ) as attempts:
            client.start()
            await self.until(lambda: attempts.await_count >= 2)
            client.stop()

    async def test_silent_connection_triggers_heartbeat_reconnect(self):
        from unittest.mock import patch
        with patch.object(pyvideohub, 'KEEPALIVE_INTERVAL', 0.01), patch.object(
            pyvideohub, 'KEEPALIVE_TIMEOUT', 0.02
        ):
            server = await self.server(respond=False)
            client = self.client(server.sockets[0].getsockname()[1])
            client.start()
            await self.until(lambda: len(self.peers) >= 2)

    async def test_nak_heartbeat_response_keeps_connection_alive(self):
        import asyncio
        from unittest.mock import patch
        with patch.object(pyvideohub, 'KEEPALIVE_INTERVAL', 0.005), patch.object(
            pyvideohub, 'KEEPALIVE_TIMEOUT', 0.03
        ):
            server = await self.server()
            client = self.client(server.sockets[0].getsockname()[1])
            client.start()
            await self.until(lambda: client.connected)
            await asyncio.sleep(0.06)
            self.assertTrue(client.connected)
            self.assertEqual(len(self.peers), 1)

    async def test_socket_is_unavailable_until_prelude_completes(self):
        client = self.client(9990)
        client.connection_made(None)
        self.assertFalse(client.connected)
        client.data_received(SmartVideoHubProtocolTest.PRELUDE)
        self.assertTrue(client.connected)
        client._stopped = True
        client.connection_lost(None)
        self.assertFalse(client.connected)
        self.assertFalse(client.is_initialised)


if __name__ == '__main__':
    unittest.main()

import asyncio
import logging
import re
import collections

from asyncio import ensure_future

_LOGGER = logging.getLogger(__name__)
SERVER_RECONNECT_DELAY = 30
SERVER_CONNECT_TIMEOUT = 10
KEEPALIVE_INTERVAL = 30
KEEPALIVE_TIMEOUT = 10

MODEL_VIDEOHUB = "VideoHub"
MODEL_STREAMING = "Streaming"
MODEL_TERANEX = "TERANEX"

class SmartVideoHub(asyncio.Protocol):
    def __init__(self, host, port, loop=None):
        self._cmdServer = host
        self._cmdServerPort = port
        self._transport = None
        self._updateCallbacks = []
        self._errorMessage = None
        self._connected = False
        self._connecting = False
        self._stopped = False
        self._connect_task = None
        self._reconnect_handle = None
        self._keepalive_task = None
        self._received = asyncio.Event()
        self._eventLoop = loop
        self.initialised = asyncio.Event()
        self.inputs = dict()
        self.filtered_inputs = dict()
        self.outputs = collections.defaultdict(dict)
        self.attrs = dict()
        self.stream_set = dict()
        self.stream_state = dict()
        self.teranex_set = dict()
        self.model = None
        self.name = ""
        self._receive_buffer = b""
        self._current_block = None

        if loop:
            _LOGGER.debug("Latching onto an existing event loop")
            self._eventLoop = loop

    def connection_made(self, transport):
        """asyncio callback for a successful connection."""
        if self._stopped:
            transport.close()
            return
        _LOGGER.debug("Connected to Black Magic Smart Video Hub API")
        self._receive_buffer = b""
        self._current_block = None
        self.initialised.clear()
        self._transport = transport
        self._connected = True
        self._connecting = False
        if transport is not None:
            self._keepalive_task = ensure_future(self.keep_alive())

    def data_received(self, data):
        """Parse complete lines while retaining partial TCP frames and block state."""
        self._received.set()
        self._receive_buffer += data
        while b"\n" in self._receive_buffer:
            raw_line, self._receive_buffer = self._receive_buffer.split(b"\n", 1)
            self._process_line(raw_line.rstrip(b"\r").decode("utf-8", errors="replace"))

    def _process_line(self, line):
        """Parse a protocol line, including numbered block headers."""
        if not line.strip():
            self._current_block = None
            return

        search = re.fullmatch(r"[A-Z][A-Z0-9 ]*:", line)
        line_conf = line.split(": ", 1)

        if search:
            self._current_block = line[:-1]
            _LOGGER.debug("Parsing block %s", self._current_block)
            if self._current_block == "END PRELUDE":
                self.initialised.set()
                self._send_update_callback(output_id=0)
        elif self._current_block == "INPUT LABELS":
            input_number = int(line.split(" ", 1)[0]) + 1
            input_label = line.split(" ", 1)[1].strip()
            self.inputs[input_number] = input_label
            if input_label != "Input " + str(input_number):
                self.filtered_inputs[input_number] = input_label
            else:
                self.filtered_inputs.pop(input_number, None)
            _LOGGER.debug("Named input %i as %s", input_number, input_label)
        elif self._current_block == "OUTPUT LABELS":
            output_number = int(line.split(" ", 1)[0]) + 1
            output_label = line.split(" ", 1)[1].strip()
            self.outputs[output_number]["name"] = output_label
            self.outputs[output_number]["output"] = output_number
            _LOGGER.debug(
                "Named output %i as %s", output_number, output_label
            )
        elif self._current_block == "VIDEO OUTPUT ROUTING":
            output_id = int(line.split(" ", 1)[0]) + 1
            input_id = int(line.split(" ", 1)[1]) + 1
            self.outputs[output_id]["input"] = input_id
            self.outputs[output_id]["input_name"] = self.get_input_name(input_id)
            _LOGGER.debug(
                "Output %i is now displaying input %i", output_id, input_id
            )
            if self.initialised.is_set():
                self._send_update_callback(output_id=output_id)
        elif self._current_block == "VIDEOHUB DEVICE":
            self.model = MODEL_VIDEOHUB
            if len(line_conf) == 2:
                self.attrs[line_conf[0]] = line_conf[1].strip()
                if line_conf[0] == "Friendly Name":
                    self.name = line_conf[1].strip()
        elif self._current_block == "IDENTITY":
            if len(line_conf) == 2:
                self.attrs[line_conf[0]] = line_conf[1].strip()
                if line_conf[0] == "Model":
                    if line_conf[1].startswith(
                        ("Blackmagic Web Presenter", "Blackmagic Streaming Encoder")
                    ):
                        self.model = MODEL_STREAMING
                elif line_conf[0] == "Label":
                    self.name = line_conf[1].strip()
        elif self._current_block == "STREAM SETTINGS":
            if len(line_conf) == 2:
                self.stream_set[line_conf[0]] = line_conf[1].strip()
            if self.initialised.is_set():
                self._send_update_callback(output_id=0)
        elif self._current_block == "STREAM STATE":
            if len(line_conf) == 2:
                self.stream_state[line_conf[0]] = line_conf[1].strip()
            if self.initialised.is_set():
                self._send_update_callback(output_id=0)
        elif self._current_block == "TERANEX MINI DEVICE":
            self.model = MODEL_TERANEX
            if len(line_conf) == 2:
                if line_conf[0] == "Unique ID":
                    self.attrs[line_conf[0]] = line_conf[1].strip()
                elif line_conf[0] == "Label":
                    self.name = line_conf[1].strip()
                self.teranex_set[line_conf[0]] = line_conf[1].strip()
            if self.initialised.is_set():
                self._send_update_callback(output_id=0)
        elif self._current_block == "VIDEO OUTPUT":
            if len(line_conf) == 2:
                self.teranex_set[line_conf[0]] = line_conf[1].strip()
            if self.initialised.is_set():
                self._send_update_callback(output_id=0)

    def connection_lost(self, exc):
        """Notify subscribers and retry until the device returns."""
        self._connected = False
        self._transport = None
        self.initialised.clear()
        if self._keepalive_task is not None:
            self._keepalive_task.cancel()
            self._keepalive_task = None
        self._send_update_callback(output_id=0)
        if not self._stopped:
            _LOGGER.warning(
                "Connection to Smart Video Hub lost; retrying in %s seconds",
                SERVER_RECONNECT_DELAY,
            )
            self._schedule_reconnect()

    def _schedule_reconnect(self):
        """Keep at most one pending retry timer."""
        if self._stopped or self._reconnect_handle is not None:
            return
        self._reconnect_handle = self._eventLoop.call_later(
            SERVER_RECONNECT_DELAY, self.connect
        )

    async def _async_connect(self):
        return await asyncio.wait_for(
            self._eventLoop.create_connection(
                lambda: self, self._cmdServer, self._cmdServerPort
            ),
            timeout=SERVER_CONNECT_TIMEOUT,
        )

    def _connection_attempt_done(self, task):
        # Retrieve background failures even when connect() was not awaited.
        error = None if task.cancelled() else task.exception()
        if task is not self._connect_task:
            return
        self._connect_task = None
        self._connecting = False
        if error is not None and not self._stopped:
            _LOGGER.warning(
                "Cannot connect to Smart Video Hub at %s:%s: %s; retrying in %s seconds",
                self._cmdServer, self._cmdServerPort, error, SERVER_RECONNECT_DELAY,
            )
            self._schedule_reconnect()

    def connect(self):
        """Start one connection attempt, shared by concurrent callers."""
        if self._reconnect_handle is not None:
            self._reconnect_handle.cancel()
            self._reconnect_handle = None
        if self._stopped:
            return None
        if self._connect_task is not None and not self._connect_task.done():
            return self._connect_task
        self._eventLoop = self._eventLoop or asyncio.get_running_loop()
        _LOGGER.info("Connecting to Smart Video Hub at %s:%s", self._cmdServer, self._cmdServerPort)
        self._connecting = True
        self._connect_task = ensure_future(self._async_connect())
        self._connect_task.add_done_callback(self._connection_attempt_done)
        return self._connect_task

    def start(self):
        """Start connecting, including retries while the device is offline."""
        self._stopped = False
        self.connect()

    def stop(self):
        """Close the connection and cancel all background work."""
        self._stopped = True
        self._connected = False
        self._connecting = False
        self.initialised.clear()
        if self._reconnect_handle is not None:
            self._reconnect_handle.cancel()
            self._reconnect_handle = None
        for task in (self._connect_task, self._keepalive_task):
            if task is not None:
                task.cancel()
        self._connect_task = self._keepalive_task = None
        if self._transport is not None:
            self._transport.close()
            self._transport = None

    def _send_update_callback(self, output_id=False):
        """Internal method to notify all update callback subscribers."""
        if not self._updateCallbacks:
            _LOGGER.debug("Update callback has not been set by client")

        for callback in self._updateCallbacks:
            callback(output_id=output_id)

    def set_input(self, outputNumber, inputNumber):
        if (
            outputNumber <= len(self.outputs)
            and inputNumber <= len(self.inputs)
            and self.connected
        ):
            _LOGGER.debug("Setting output %i to input %i", outputNumber, inputNumber)
            command = (
                "VIDEO OUTPUT ROUTING:\n"
                + str(outputNumber - 1)
                + " "
                + str(inputNumber - 1)
                + "\n\n"
            )
            self._transport.write(command.encode("ascii"))

    def set_input_by_name(self, outputNumber, inputName):
        input_list = self.get_input_list()
        if inputName in input_list and self._connected:
            self.set_input(outputNumber, input_list.index(inputName) + 1)
            return True
        else:
            _LOGGER.debug(
                "Input %s was not found in the list of inputs or the server was disconnected",
                inputName,
            )
            return False

    def get_input_list(self, filter_inputs=False) -> list[str]:
        # Convert the dictionary to a list - remove the last value which seems to be a default object
        if filter_inputs:
            return list(self.filtered_inputs.values())
        else:
            return list(self.inputs.values())

    def get_inputs(self, filter_inputs=False):
        if filter_inputs:
            return self.filtered_inputs
        else:
            return self.inputs

    def get_input_name(self, input_number):
        if input_number in self.inputs:
            return self.inputs[input_number]
        else:
            return "Input %d" % input_number

    def get_selected_input(self, output_number):
        if output_number in self.outputs:
            return self.outputs[output_number].get("input")
        else:
            return None

    async def keep_alive(self):
        """Detect silent TCP failures as well as explicit disconnects."""
        while self._connected and not self._stopped:
            await asyncio.sleep(KEEPALIVE_INTERVAL)
            if not self._connected or self._stopped:
                return
            try:
                self._received.clear()
                self._transport.write(b"PING:\n\n")
                await asyncio.wait_for(self._received.wait(), KEEPALIVE_TIMEOUT)
            except (TimeoutError, OSError):
                _LOGGER.warning("Smart Video Hub heartbeat failed; reconnecting")
                if self._transport is not None:
                    self._transport.abort()
                return

    def get_outputs(self):
        return self.outputs

    @property
    def error_message(self):
        """Returns the last error message, or None if there were no errors."""
        return self._errorMessage

    @property
    def is_initialised(self):
        return self.initialised.is_set()

    @property
    def connected(self):
        return self._connected and self.initialised.is_set()

    def add_update_callback(self, method):
        """Public method to add a callback subscriber."""
        self._updateCallbacks.append(method)
        return lambda: self.remove_update_callback(method)

    def remove_update_callback(self, method):
        """Remove a previously registered update callback."""
        if method in self._updateCallbacks:
            self._updateCallbacks.remove(method)

    def set_video_mode(self, mode):
        command = "STREAM SETTINGS:\nVideo Mode: %s\n\n" % mode
        self._transport.write(command.encode("ascii"))

    def set_stream_platform(self, platform):
        command = "STREAM SETTINGS:\nCurrent Platform: %s\n\n" % platform
        self._transport.write(command.encode("ascii"))

    def set_stream_key(self, mode):
        command = "STREAM SETTINGS:\nStream Key: %s\n\n" % mode
        self._transport.write(command.encode("ascii"))

    def set_quality_level(self, mode):
        command = "STREAM SETTINGS:\nCurrent Quality Level: %s\n\n" % mode
        self._transport.write(command.encode("ascii"))

    def set_lut(self, lut_id):
        if isinstance(lut_id, int) and int(lut_id) == 1:
            lut = "Lut 0"
        elif isinstance(lut_id, int) and int(lut_id) == 2:
            lut = "Lut 1"
        elif isinstance(lut_id, int):
            lut = "none"
        elif isinstance(lut_id, str):
            lut = lut_id
        command = "VIDEO OUTPUT:\nLut on loop: true\nLut selection: %s\n\n" % lut
        self._transport.write(command.encode("ascii"))

    def set_steam_state(self, mode):
        command = "STREAM STATE:\nAction: %s\n\n" % ("Start" if mode else "Stop")
        self._transport.write(command.encode("ascii"))

    def reboot(self):
        command = "SHUTDOWN:\nAction: Reboot\n\n"
        self._transport.write(command.encode("ascii"))

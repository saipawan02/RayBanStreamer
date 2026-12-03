"""Checks the backend-to-app speech contract without a physical device."""

import asyncio
import os
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi import HTTPException

from app_task8 import ControlConnection, SpeakRequest, control_connections, control_sessions, speak_to_session


class FakeSocket:
    def __init__(self):
        self.messages = []

    async def send_json(self, message):
        self.messages.append(message)


class ControlTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.token_patch = patch.dict(os.environ, {"TELEMETRY_TOKEN": "test-secret"})
        self.token_patch.start()
        self.session_id = str(uuid4())
        self.socket = FakeSocket()
        self.connection = ControlConnection(self.socket)
        control_connections[self.session_id] = self.connection

    async def asyncTearDown(self):
        control_connections.clear()
        self.token_patch.stop()

    async def test_message_reaches_app_and_returns_played(self):
        request = asyncio.create_task(speak_to_session(
            self.session_id, SpeakRequest(text="Hello glasses")
        ))
        await asyncio.sleep(0)
        message = self.socket.messages[0]
        self.assertEqual(message["type"], "speak")
        self.assertEqual(message["text"], "Hello glasses")
        self.connection.pending[message["id"]].set_result("played")
        self.assertEqual((await request)["status"], "played")
        self.assertFalse(self.connection.pending)

    async def test_lists_sessions_without_token_and_rejects_disconnected_app(self):
        self.assertEqual(await control_sessions(), {"sessions": [self.session_id]})
        control_connections.clear()
        with self.assertRaises(HTTPException) as error:
            await speak_to_session(self.session_id, SpeakRequest(text="Hello"))
        self.assertEqual(error.exception.status_code, 409)

    async def test_failed_playback_is_reported(self):
        request = asyncio.create_task(speak_to_session(
            self.session_id, SpeakRequest(text="Hello")
        ))
        await asyncio.sleep(0)
        message_id = self.socket.messages[0]["id"]
        self.connection.pending[message_id].set_result("failed")
        with self.assertRaises(HTTPException) as error:
            await request
        self.assertEqual(error.exception.status_code, 502)


if __name__ == "__main__":
    unittest.main()

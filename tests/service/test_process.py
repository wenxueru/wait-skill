from __future__ import annotations

import asyncio
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from wait.service import process


class ProcessTest(unittest.IsolatedAsyncioTestCase):
    async def test_timeout_includes_lock_wait(self) -> None:
        runner = process.StateCommandRunner()
        async with runner.locks["goal"]:
            with patch.object(process, "STATE_COMMAND_TIMEOUT", 0.01):
                result = await asyncio.wait_for(runner.run("goal", ["check"], Path.cwd()), timeout=0.1)
        self.assertEqual(result["code"], 124)

    async def test_program_output_is_bounded_and_timeout_is_reported(self) -> None:
        cwd = str(Path.cwd())
        result = await process.run_program([sys.executable, "-c", "print('x'*100000)"], 2, cwd)
        self.assertTrue(result["output_truncated"])
        self.assertEqual(len(result["stdout"]), process.MAX_PROGRAM_OUTPUT_BYTES)
        result = await process.run_program([sys.executable, "-c", "import time; time.sleep(30)"], 0.05, cwd)
        self.assertEqual(result["event"], "timeout")
        self.assertIsNone(result["exit_code"])

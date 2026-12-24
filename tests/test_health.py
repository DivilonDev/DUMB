import asyncio
import threading
import types
import unittest
from unittest.mock import patch

from api.routers import health as health_router


class HealthRouterTests(unittest.TestCase):
    def test_concurrent_health_requests_share_only_the_in_flight_subprocess(self):
        subprocess_started = threading.Event()
        release_subprocess = threading.Event()
        result = types.SimpleNamespace(returncode=0, stderr="")

        def wait_for_release(*_args, **_kwargs):
            subprocess_started.set()
            release_subprocess.wait(timeout=2)
            return result

        async def verify_requests():
            requests = [
                asyncio.create_task(health_router.health_check()) for _ in range(8)
            ]
            await asyncio.to_thread(subprocess_started.wait, 1)
            await asyncio.sleep(0.02)
            release_subprocess.set()
            responses = await asyncio.gather(*requests)
            return responses

        release_timer = threading.Timer(1, release_subprocess.set)
        release_timer.start()
        try:
            with patch.object(
                health_router.subprocess, "run", side_effect=wait_for_release
            ) as run:
                responses = asyncio.run(verify_requests())
                self.assertEqual(responses, [{"status": "healthy"}] * 8)
                asyncio.run(health_router.health_check())
                self.assertEqual(run.call_count, 2)
        finally:
            release_subprocess.set()
            release_timer.cancel()

    def test_cancelling_one_health_waiter_does_not_cancel_shared_subprocess(self):
        subprocess_started = threading.Event()
        release_subprocess = threading.Event()
        result = types.SimpleNamespace(returncode=0, stderr="")

        def wait_for_release(*_args, **_kwargs):
            subprocess_started.set()
            release_subprocess.wait(timeout=2)
            return result

        async def verify_cancellation():
            cancelled_waiter = asyncio.create_task(health_router.health_check())
            await asyncio.to_thread(subprocess_started.wait, 1)
            surviving_waiter = asyncio.create_task(health_router.health_check())
            await asyncio.sleep(0.02)
            cancelled_waiter.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await cancelled_waiter
            release_subprocess.set()
            return await surviving_waiter

        release_timer = threading.Timer(1, release_subprocess.set)
        release_timer.start()
        try:
            with patch.object(
                health_router.subprocess, "run", side_effect=wait_for_release
            ) as run:
                response = asyncio.run(verify_cancellation())
            self.assertEqual(response, {"status": "healthy"})
            run.assert_called_once()
        finally:
            release_subprocess.set()
            release_timer.cancel()

    def test_failed_health_check_does_not_poison_the_next_request(self):
        result = types.SimpleNamespace(returncode=0, stderr="")

        with patch.object(
            health_router.subprocess,
            "run",
            side_effect=[RuntimeError("healthcheck failed"), result],
        ) as run:
            with self.assertRaises(health_router.HTTPException) as exc:
                asyncio.run(health_router.health_check())
            self.assertEqual(exc.exception.status_code, 500)

            response = asyncio.run(health_router.health_check())

        self.assertEqual(response, {"status": "healthy"})
        self.assertEqual(run.call_count, 2)

    def test_health_returns_healthy_when_healthcheck_succeeds(self):
        result = types.SimpleNamespace(returncode=0, stderr="")

        with patch.object(health_router.subprocess, "run", return_value=result) as run:
            response = asyncio.run(health_router.health_check())

        run.assert_called_once()
        called_args, called_kwargs = run.call_args
        self.assertEqual(called_args[0][0], health_router.sys.executable)
        self.assertEqual(called_args[0][1], health_router.healthcheck_script())
        self.assertTrue(called_kwargs["capture_output"])
        self.assertTrue(called_kwargs["text"])
        self.assertEqual(called_kwargs["timeout"], 8)
        self.assertEqual(response, {"status": "healthy"})

    def test_health_reports_unhealthy_on_non_zero_exit_code(self):
        result = types.SimpleNamespace(returncode=1, stderr="boom")

        with patch.object(health_router.subprocess, "run", return_value=result) as run:
            response = asyncio.run(health_router.health_check())

        run.assert_called_once()
        self.assertEqual(response, {"status": "unhealthy", "details": "boom"})

    def test_health_enforces_timeout(self):
        result = types.SimpleNamespace(returncode=0, stderr="")

        with patch.object(health_router.subprocess, "run", return_value=result) as run:
            asyncio.run(health_router.health_check())

        called_kwargs = run.call_args.kwargs
        self.assertEqual(called_kwargs["timeout"], 8)

    def test_healthcheck_subprocess_does_not_block_event_loop(self):
        release_subprocess = threading.Event()
        result = types.SimpleNamespace(returncode=0, stderr="")

        def wait_for_release(*_args, **_kwargs):
            release_subprocess.wait()
            return result

        async def verify_responsiveness():
            health_request = asyncio.create_task(health_router.health_check())
            heartbeat = asyncio.create_task(asyncio.sleep(0.02))
            await heartbeat
            responsive = not release_subprocess.is_set()
            release_subprocess.set()
            response = await health_request
            return responsive, response

        release_timer = threading.Timer(1, release_subprocess.set)
        release_timer.start()
        try:
            with patch.object(
                health_router.subprocess, "run", side_effect=wait_for_release
            ):
                responsive, response = asyncio.run(verify_responsiveness())
        finally:
            release_subprocess.set()
            release_timer.cancel()

        self.assertTrue(responsive)
        self.assertEqual(response, {"status": "healthy"})

    def test_health_sanitizes_newlines_in_stderr(self):
        result = types.SimpleNamespace(returncode=1, stderr="boom\nline2\nline3")

        with patch.object(health_router.subprocess, "run", return_value=result) as run:
            response = asyncio.run(health_router.health_check())

        run.assert_called_once()
        self.assertNotIn("\n", response["details"])

    def test_health_maps_timeout_to_504(self):
        with patch.object(
            health_router.subprocess,
            "run",
            side_effect=health_router.subprocess.TimeoutExpired(
                cmd=[
                    health_router.sys.executable,
                    health_router.healthcheck_script(),
                ],
                timeout=8,
            ),
        ):
            with self.assertRaises(health_router.HTTPException) as exc:
                asyncio.run(health_router.health_check())

        self.assertEqual(exc.exception.status_code, 504)


if __name__ == "__main__":
    unittest.main()

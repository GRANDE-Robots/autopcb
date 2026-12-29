"""isolation.py: run native KiCad checks in a fresh worker process.

KiCad 10 LoadBoard returns non-owning wrappers. Repeated loads accumulate native
boards; forcing their destructors can invalidate other SWIG types. Workers only
handle saved-file snapshots and exit after one operation. No editor is opened.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import multiprocessing
import math
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

from core.native_command import (
    NativeCommand,
    NativeCommandError,
    NativeResourceError,
)
from pcb.net_routing.steps import tell_step


# Windows refuses the handle of a worker that another thread has just closed.
_WORKERS_LOCK = threading.RLock()


class ParentWatch:
    """Ends a worker process when the process that started it is gone.

    A worker that waits for work does not notice that, and keeps its memory for good.
    """

    def __call__(self) -> None:
        """Watch the parent from a background thread of the calling worker."""
        threading.Thread(target=self._follow, daemon=True).start()

    @staticmethod
    def _follow() -> None:
        """Wait for the parent to end, then end this process at once."""
        multiprocessing.parent_process().join()
        os._exit(1)


end_with_parent = ParentWatch()


class NativeRun:
    """Runs one function in a short-lived spawned worker and returns its plain result.

    The module-level instance run_native is the callable used across the package.
    """

    @staticmethod
    def _start(process, function) -> None:
        """Start a worker process with project imports pinned and no replay of the parent CLI.

        Inputs:
            process: The multiprocessing process to start.
            function: The operation the worker will run; its module decides whether the
                parent's __main__ spec and file are hidden while the process starts.
        Outputs:
            None. The parent's __main__ attributes and sys.path are restored afterwards.
        """
        root = str(Path(__file__).resolve().parents[2])
        main = sys.modules["__main__"]
        missing = object()
        with _WORKERS_LOCK:
            spec, filename = (
                getattr(main, "__spec__", missing),
                getattr(main, "__file__", missing),
            )
            sys.path.insert(0, root)
            try:
                if getattr(function, "__module__", "") != "__main__":
                    main.__spec__ = None
                    main.__dict__.pop("__file__", None)
                process.start()
            finally:
                sys.path.remove(root)
                for name, value in (("__spec__", spec), ("__file__", filename)):
                    if value is missing:
                        main.__dict__.pop(name, None)
                    else:
                        setattr(main, name, value)

    @staticmethod
    def _execute(channel, forward_progress: bool) -> None:
        """Worker entry point: receive an operation, run it and send back the outcome.

        Inputs:
            channel: The child end of the duplex pipe.
            forward_progress: When true, the operation receives a progress callback that
                sends each value to the parent.
        Outputs:
            None. The channel receives ready, then progress records, then either a result
            or an error message holding the exception type name and text.
        """
        from core.pcb_io import quiet_duplicate_image_handlers

        end_with_parent()
        try:
            # Send no board payload in Process.start(): a child which cannot import
            # its bootstrap can die before draining that pipe and deadlock its
            # parent. recv() drains the framed operation before unpickling it.
            channel.send(("ready", None))
            function, args, kwargs = channel.recv()
            tell_step.listener = lambda value: channel.send(("progress", value))
            if forward_progress:
                kwargs["progress"] = tell_step.listener
            with quiet_duplicate_image_handlers():
                result = function(*args, **kwargs)
            channel.send(("result", result))
        except BaseException as error:
            channel.send(("error", (type(error).__name__, str(error))))
        finally:
            channel.close()

    @staticmethod
    def stop(process) -> None:
        """Reap only the worker we created and its headless child checks.

        Inputs:
            process: The worker process; a live one is terminated, then killed if needed.
        """
        if process.is_alive():
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                    capture_output=True,
                    check=False,
                    timeout=15,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
            if process.is_alive():
                process.terminate()
            process.join(timeout=10)
            if process.is_alive():
                process.kill()
                process.join(timeout=5)

    @staticmethod
    def stop_all() -> None:
        """Stop the workers of all threads, which close their own afterwards."""
        with _WORKERS_LOCK:
            for process in multiprocessing.active_children():
                NativeRun.stop(process)

    def __call__(
        self,
        function: Callable,
        *args,
        progress=None,
        forward_progress: bool = False,
        heartbeat=None,
        heartbeat_interval: float = 50.0,
        **kwargs,
    ):
        """Return plain records only after a fresh native worker exits successfully.

        The Windows routing job limit is inherited by the worker and its children.
        Errors and interruption cannot publish a board or be mistaken for completion.

        Inputs:
            function: Picklable callable run in the worker.
            args, kwargs: Arguments passed to the callable.
            progress: Parent-side callback for progress values the worker forwards and
                for the steps it tells. Without one, a worker passes them to its parent.
            forward_progress: Pass a progress callback into the worker call.
            heartbeat: Optional parent-side callable run when the worker is silent.
            heartbeat_interval: Seconds of silence before the heartbeat runs.
        Outputs:
            The callable's result. Raises ValueError for an invalid heartbeat and
            RuntimeError when the worker never becomes ready, exits abnormally or returns
            no result. A worker exception is re-raised as the matching known type, or as
            RuntimeError.
        """
        if heartbeat is not None and (
            not callable(heartbeat)
            or isinstance(heartbeat_interval, bool)
            or not isinstance(heartbeat_interval, (int, float))
            or not math.isfinite(heartbeat_interval)
            or heartbeat_interval <= 0
        ):
            raise ValueError("A heartbeat needs a callable and positive interval")
        context = multiprocessing.get_context("spawn")
        incoming, outgoing = context.Pipe(duplex=True)
        process = context.Process(
            target=NativeRun._execute,
            args=(outgoing, forward_progress),
            name="autopcb-native-check",
        )
        started = False
        try:
            NativeRun._start(process, function)
            started = True
            outgoing.close()
            received_result = False
            result = None
            failure = None
            sent = False
            boot_started = time.monotonic()
            last_update = time.monotonic()
            while True:
                if incoming.poll(0.25):
                    try:
                        kind, value = incoming.recv()
                    except EOFError:
                        break
                    if kind == "ready" and not sent:
                        incoming.send((function, args, kwargs))
                        sent = True
                        last_update = time.monotonic()
                    elif kind == "progress":
                        if listener := progress or tell_step.listener:
                            listener(value)
                        last_update = time.monotonic()
                    elif kind == "result":
                        received_result, result = True, value
                        break
                    elif kind == "error":
                        failure = value
                        break
                    else:
                        raise RuntimeError("Native worker returned an invalid message")
                elif not process.is_alive():
                    break
                if not sent and time.monotonic() - boot_started > 30:
                    raise RuntimeError(
                        "Native worker did not become ready; no operation was sent"
                    )
                if heartbeat and time.monotonic() - last_update >= heartbeat_interval:
                    heartbeat()
                    last_update = time.monotonic()
            process.join(timeout=10)
            # A thread that starts another worker may be collecting this one.
            with _WORKERS_LOCK:
                alive = process.is_alive()
            if alive or process.exitcode != 0:
                detail = (
                    "did not exit"
                    if alive
                    else NativeCommand.exit_description(process.exitcode)
                )
                raise RuntimeError(
                    f"Native worker stopped unexpectedly ({detail}); the saved PCB was not changed"
                )
            if failure:
                name, message = failure
                from pcb.net_routing.checkpoint import UnsupportedRoutingRequest

                error_type = {
                    "ValueError": ValueError,
                    "OSError": OSError,
                    "RuntimeError": RuntimeError,
                    "MemoryError": MemoryError,
                    "UnsupportedRoutingRequest": UnsupportedRoutingRequest,
                    "NativeCommandError": NativeCommandError,
                    "NativeResourceError": NativeResourceError,
                }.get(name, RuntimeError)
                raise error_type(message or name)
            if not received_result:
                raise RuntimeError(
                    "Native worker returned no result; the saved PCB was not changed"
                )
            return result
        finally:
            incoming.close()
            outgoing.close()
            if started:
                with _WORKERS_LOCK:
                    NativeRun.stop(process)
                    process.close()


run_native = NativeRun()

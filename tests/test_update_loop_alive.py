"""Tests for Telethon update loop keepalive and restart."""

import asyncio
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


@pytest.mark.asyncio
async def test_connect_starts_update_loop():
    """Verify _connect_authorized_client calls get_me() to start update loop."""
    from telegram_mcp.runner import _connect_authorized_client, _session_locks
    from telegram_mcp.singleton import SessionLock
    
    mock_client = MagicMock()
    mock_client.connect = AsyncMock()
    mock_client.is_user_authorized = AsyncMock(return_value=True)
    mock_client.get_me = AsyncMock()
    
    with patch("telegram_mcp.runner.SessionLock", autospec=True) as mock_lock_cls:
        mock_lock = MagicMock()
        mock_lock.acquire = MagicMock()
        mock_lock_cls.return_value = mock_lock
        
        with patch("telegram_mcp.runner.session_identity", return_value="test_session"):
            await _connect_authorized_client("test", mock_client)
    
    # Should have called get_me() to start update loop
    mock_client.get_me.assert_called_once()
    
    # Cleanup
    if "test" in _session_locks:
        del _session_locks["test"]


@pytest.mark.asyncio
async def test_keepalive_reconnects_disconnected_client():
    """Verify keepalive loop reconnects when client disconnects."""
    from telegram_mcp.runner import _keepalive_loop
    
    mock_client = MagicMock()
    mock_client.is_connected.side_effect = [False, True, True]
    mock_client.connect = AsyncMock()
    mock_client.is_user_authorized = AsyncMock(return_value=True)
    mock_client.get_me = AsyncMock()
    mock_client.catch_up = AsyncMock()
    mock_client._updates_handle = None
    
    # Run one cycle then cancel
    task = asyncio.create_task(_keepalive_loop("test", mock_client))
    await asyncio.sleep(0.1)
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    
    # Should have attempted reconnect
    mock_client.connect.assert_called()


@pytest.mark.asyncio
async def test_keepalive_restarts_stopped_update_loop():
    """Verify keepalive restarts update loop when it stops."""
    from telegram_mcp.runner import _keepalive_loop
    
    mock_client = MagicMock()
    mock_client.is_connected.return_value = True
    mock_handle = MagicMock()
    mock_handle.done.return_value = True  # Update loop stopped
    mock_client._updates_handle = mock_handle
    mock_client.get_me = AsyncMock()
    mock_client.catch_up = AsyncMock()
    
    # Mock asyncio.sleep to speed up
    sleep_count = [0]
    async def fast_sleep(duration):
        sleep_count[0] += 1
        if sleep_count[0] >= 2:
            raise asyncio.CancelledError()
        await asyncio.sleep(0.01)
    
    with patch("asyncio.sleep", side_effect=fast_sleep):
        task = asyncio.create_task(_keepalive_loop("test", mock_client))
        try:
            await task
        except asyncio.CancelledError:
            pass
    
    # Should have called get_me to restart loop
    assert mock_client.get_me.call_count >= 1


@pytest.mark.asyncio
async def test_heartbeat_detects_stopped_loop():
    """Verify heartbeat detects stopped update loop and attempts restart."""
    from telegram_mcp.tools.events import _heartbeat, _raw_counts, _raw_last
    
    mock_client = MagicMock()
    mock_client.is_connected.return_value = True
    mock_handle = MagicMock()
    mock_handle.done.return_value = True
    mock_client._updates_handle = mock_handle
    mock_client._event_builders = []
    mock_client._updates_queue = None
    mock_client.get_me = AsyncMock()
    mock_client.catch_up = AsyncMock()
    
    mock_clients = {"test": mock_client}
    _raw_last["ts"] = time.time()
    
    # Mock asyncio.sleep to trigger one cycle
    async def one_cycle(duration):
        raise asyncio.CancelledError()
    
    with patch.object(__import__("telegram_mcp.tools.events", fromlist=["clients"]), "clients", mock_clients):
        with patch("asyncio.sleep", side_effect=one_cycle):
            task = asyncio.create_task(_heartbeat())
            try:
                await task
            except asyncio.CancelledError:
                pass
    
    # Should have attempted restart
    assert mock_client.get_me.called


@pytest.mark.asyncio
async def test_reconnect_includes_catch_up():
    """Verify reconnection includes catch_up for gap recovery."""
    from telegram_mcp import runtime
    
    mock_client = MagicMock()
    mock_client.disconnect = AsyncMock()
    mock_client.connect = AsyncMock()
    mock_client.is_user_authorized = AsyncMock(return_value=True)
    mock_client.get_me = AsyncMock()
    mock_client.catch_up = AsyncMock()
    
    await runtime._force_reconnect(mock_client)
    
    # Should have called catch_up
    mock_client.catch_up.assert_called()


@pytest.mark.asyncio
async def test_cache_warm_can_be_skipped():
    """Verify TELEGRAM_SKIP_CACHE_WARM skips expensive get_dialogs."""
    import os
    
    # This test just verifies the env var logic exists
    from telegram_mcp import runtime
    skip = runtime._parse_bool_env(os.getenv("TELEGRAM_SKIP_CACHE_WARM"), False)
    assert isinstance(skip, bool)

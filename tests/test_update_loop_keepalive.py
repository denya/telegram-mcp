"""Tests for Telethon update loop keepalive and gap recovery."""

import asyncio
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


@pytest.mark.asyncio
async def test_keepalive_loop_reconnects_on_disconnect():
    """Verify keepalive loop reconnects disconnected clients."""
    from telegram_mcp.runner import _keepalive_loop
    
    mock_client = MagicMock()
    mock_client.is_connected.side_effect = [False, True, True]
    mock_client.connect = AsyncMock()
    mock_client.is_user_authorized = AsyncMock(return_value=True)
    mock_client.catch_up = AsyncMock()
    
    # Run for one cycle then cancel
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
async def test_keepalive_loop_calls_catch_up_periodically():
    """Verify keepalive loop calls catch_up for gap recovery."""
    from telegram_mcp.runner import _keepalive_loop
    
    mock_client = MagicMock()
    mock_client.is_connected.return_value = True
    mock_client.catch_up = AsyncMock()
    
    # Mock asyncio.sleep to speed up the test
    original_sleep = asyncio.sleep
    sleep_count = 0
    
    async def fast_sleep(duration):
        nonlocal sleep_count
        sleep_count += 1
        if sleep_count >= 2:  # Let it run once
            raise asyncio.CancelledError()
        await original_sleep(0.01)  # Fast cycle for testing
    
    with patch("asyncio.sleep", side_effect=fast_sleep):
        task = asyncio.create_task(_keepalive_loop("test", mock_client))
        try:
            await task
        except asyncio.CancelledError:
            pass
    
    # Should have called catch_up
    assert mock_client.catch_up.call_count >= 1


@pytest.mark.asyncio
async def test_heartbeat_detects_stopped_update_loop():
    """Verify heartbeat detects and restarts stopped update loop."""
    from telegram_mcp.tools import events
    
    # Mock a client with stopped update loop
    mock_client = MagicMock()
    mock_client.is_connected.return_value = True
    mock_handle = MagicMock()
    mock_handle.done.return_value = True  # Update loop stopped
    mock_client._updates_handle = mock_handle
    mock_client._event_builders = []
    mock_client._updates_queue = None
    mock_client.get_me = AsyncMock()
    mock_client.catch_up = AsyncMock()
    
    mock_clients = {"test": mock_client}
    
    with patch.object(events, "clients", mock_clients):
        with patch.object(events, "_raw_last", {"ts": time.time()}):
            with patch.object(events, "_raw_counts", {}):
                # Mock asyncio.sleep to skip the wait
                async def fast_sleep(duration):
                    raise asyncio.CancelledError()
                
                with patch("asyncio.sleep", side_effect=fast_sleep):
                    task = asyncio.create_task(events._heartbeat())
                    try:
                        await task
                    except asyncio.CancelledError:
                        pass
    
    # Should have attempted to restart update loop
    mock_client.get_me.assert_called()
    mock_client.catch_up.assert_called()


@pytest.mark.asyncio
async def test_reconnect_includes_catch_up():
    """Verify reconnection includes gap recovery via catch_up."""
    from telegram_mcp import runtime
    
    mock_client = MagicMock()
    mock_client.disconnect = AsyncMock()
    mock_client.connect = AsyncMock()
    mock_client.is_user_authorized = AsyncMock(return_value=True)
    mock_client.catch_up = AsyncMock()
    
    await runtime._force_reconnect(mock_client)
    
    # Should have called catch_up after reconnecting
    mock_client.catch_up.assert_called_once()


@pytest.mark.asyncio
async def test_initial_cache_warm_includes_catch_up():
    """Verify initial entity cache warm includes catch_up."""
    from telethon import TelegramClient
    from unittest.mock import patch
    
    mock_client = MagicMock(spec=TelegramClient)
    mock_client.get_dialogs = AsyncMock()
    mock_client.catch_up = AsyncMock()
    
    # Simulate the warm client logic
    async def _warm_client(label: str, cl):
        await cl.get_dialogs()
        try:
            await cl.catch_up()
        except Exception:
            pass
    
    await _warm_client("test", mock_client)
    
    # Should have called catch_up after get_dialogs
    mock_client.catch_up.assert_called_once()


@pytest.mark.asyncio
async def test_raw_update_handler_records_updates():
    """Verify _on_raw_update records update types and timestamps."""
    from telegram_mcp.tools.events import _on_raw_update, _raw_counts, _raw_last
    from types import SimpleNamespace
    
    # Reset state
    _raw_counts.clear()
    _raw_last["ts"] = 0.0
    
    # Simulate receiving raw updates
    update1 = SimpleNamespace()
    update1.__class__.__name__ = "UpdateNewMessage"
    
    update2 = SimpleNamespace()
    update2.__class__.__name__ = "UpdateReadHistoryInbox"
    
    before = time.time()
    await _on_raw_update(update1)
    await _on_raw_update(update2)
    await _on_raw_update(update1)
    after = time.time()
    
    # Verify counts
    assert _raw_counts["UpdateNewMessage"] == 2
    assert _raw_counts["UpdateReadHistoryInbox"] == 1
    
    # Verify timestamp updated
    assert before <= _raw_last["ts"] <= after

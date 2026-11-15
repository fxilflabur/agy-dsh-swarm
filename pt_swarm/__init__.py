"""pt-swarm: board engine, plugin bridge, and CLI."""

from .board_manager import BoardManager
from .stall_monitor import SwarmStallMonitor
from .swarm_tools import SwarmToolHandlers
from .worker_runner import WorkerProcessManager
from .workspace_manager import WorkspaceManager

__version__ = "1.0.0"

__all__ = [
    "BoardManager",
    "SwarmStallMonitor",
    "SwarmToolHandlers",
    "WorkerProcessManager",
    "WorkspaceManager",
]

"""Local STDIO tools for delegating the designated sample task."""
import argparse
from pathlib import Path

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import BaseModel

from agent_directory import request
from agents import STATE, load_settings


class Peer(BaseModel):
    id: str
    name: str
    online: bool
    ready: bool
    this_pc: bool


class Submission(BaseModel):
    id: str
    status: str


class Task(Submission):
    source: str
    target: str
    result: str


def create_server(state_dir):
    mcp = FastMCP("agent_network")

    def profile():
        member = load_settings(state_dir).get("profile")
        if not member:
            raise ValueError("Open the Codex Network dashboard and host or join a directory first.")
        return member

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
    def list_peers() -> list[Peer]:
        """List registered PCs and their online and sample availability."""
        member = profile()
        return [Peer(**peer, this_pc=peer["id"] == member["id"]) for peer in request(member, "peers")]

    @mcp.tool(annotations=ToolAnnotations(
        readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False,
    ))
    def submit_task(peer_id: str) -> Submission:
        """Ask another online PC to summarize its locally designated sample. Returns a task ID."""
        return Submission(**request(profile(), "submit", target=peer_id))

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
    def get_task(task_id: str) -> Task:
        """Get an incoming or outgoing task's status and summary by task ID."""
        return Task(**request(profile(), "status", task_id=task_id))

    return mcp


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", type=Path, default=STATE)
    create_server(parser.parse_args().state_dir).run()

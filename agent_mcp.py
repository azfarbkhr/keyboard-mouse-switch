"""Local STDIO tools for delegating prompts to another Codex worker."""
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
    prompt_ready: bool = False
    this_pc: bool


class Submission(BaseModel):
    id: str
    status: str


class Task(Submission):
    source: str
    target: str
    result: str
    prompt: str | None = None


def create_server(state_dir):
    mcp = FastMCP("agent_network")

    def profile():
        member = load_settings(state_dir).get("profile")
        if not member:
            raise ValueError("Connect to another PC in the Codex Network dashboard first.")
        return member

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
    def list_peers() -> list[Peer]:
        """List connected PCs. An online peer with prompt_ready accepts delegated prompts."""
        member = profile()
        return [Peer(**peer, this_pc=peer["id"] == member["id"]) for peer in request(member, "peers")]

    @mcp.tool(annotations=ToolAnnotations(
        readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=True,
    ))
    def submit_task(peer_id: str, prompt: str) -> Submission:
        """Send a custom prompt to a peer ID from list_peers. The peer runs it in its configured workspace and returns a task ID."""
        return Submission(**request(profile(), "submit_prompt", target=peer_id, prompt=prompt))

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
    def get_task(task_id: str) -> Task:
        """Get an incoming or outgoing task's status, prompt, and eventual response by task ID."""
        return Task(**request(profile(), "status", task_id=task_id))

    return mcp


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", type=Path, default=STATE)
    create_server(parser.parse_args().state_dir).run()

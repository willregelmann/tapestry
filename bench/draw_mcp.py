"""Tapestry's MCP server with the window a drawer subagent is shown set from STUDY_AGENT_CHARS, for
bench.study draw.

    STUDY_AGENT_CHARS=4000 TAPESTRY_HOME=... python -m bench.draw_mcp
"""

import os

from tapestry import consolidate, mcp_server

if __name__ == "__main__":
    if os.environ.get("STUDY_AGENT_CHARS"):
        consolidate.AGENT_READING_CHARS = int(os.environ["STUDY_AGENT_CHARS"])
    mcp_server.serve()

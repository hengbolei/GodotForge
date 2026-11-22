"""MCP access for external agents (M9, docs/design/MCP.md).

endpoint - the per-project endpoint file the bridge reads (port, MCP token, project root)
mapping  - registry tools -> MCP tool definitions and results
hub      - the Runtime side: the agent channel and one suggest-mode session per MCP connection
bridge   - the stdio process an MCP client starts (--mode mcp)"""

"""MCP handshake and requests over Streamable HTTP or a configured local process."""

import asyncio
from contextlib import AsyncExitStack

from .integration_tools import bounded_json


async def mcp_request(config, cwd, method=None, *, cursor=None, **kwargs):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    from mcp.client.streamable_http import streamable_http_client
    from mcp.types import PaginatedRequestParams

    async with asyncio.timeout(20), AsyncExitStack() as stack:
        if isinstance(config, str):
            import httpx2

            endpoint = httpx2.URL(config)

            async def check_destination(request):
                if request.url != endpoint:
                    raise ValueError("MCP 请求只能发往已授权的端点。")

            http = await stack.enter_async_context(httpx2.AsyncClient(
                event_hooks={"request": [check_destination]}, trust_env=False,
            ))
            transport = streamable_http_client(config, http_client=http)
        else:
            transport = stdio_client(StdioServerParameters(
                command=config[0], args=list(config[1:]), cwd=str(cwd),
            ))
        streams = await stack.enter_async_context(transport)
        client = await stack.enter_async_context(ClientSession(streams[0], streams[1]))
        initialized = await client.initialize()
        if method is None:
            return initialized.server_info.name
        if cursor is not None:
            kwargs["params"] = PaginatedRequestParams(cursor=cursor)
        value = await getattr(client, method)(**kwargs)
        return bounded_json(value.model_dump(mode="json", by_alias=True))

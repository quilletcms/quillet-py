"""The private-file proxy as a FastAPI or Starlette route (spec §6.1).

```python
from quilletcms.fastapi import asset_route
app.add_api_route("/media/{asset_id}", asset_route(aq), methods=["GET", "HEAD"])
```

It uses only Starlette, so it mounts in a plain Starlette app too. Every rule is in
`quilletcms.proxy`; this module moves the bytes. Deciding whether *this reader* may
see the file is the site's job: guard the route with the site's own dependency.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack
from typing import cast

import anyio
import httpx
from starlette.requests import Request
from starlette.responses import Response, StreamingResponse
from starlette.types import Receive, Scope, Send

from quilletcms.aclient import AsyncQuillet
from quilletcms.proxy import BAD_GATEWAY, Answer, plan_request, plan_response


def _bare(answer: Answer) -> Response:
    return Response(status_code=answer.status, headers=dict(answer.headers))


class _Proxied(StreamingResponse):
    """The upstream body, streamed; the upstream is closed however the answer ends —
    the body finished, the reader gone, or an error."""

    def __init__(self, answer: Answer, body: AsyncIterator[bytes], upstream: AsyncExitStack):
        super().__init__(body, status_code=answer.status, headers=dict(answer.headers))
        self._upstream = upstream

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            # A reader that went away cancels the response; closing must still finish.
            with anyio.CancelScope(shield=True):
                await self._upstream.aclose()


def asset_route(client: AsyncQuillet) -> Callable[[Request], Awaitable[Response]]:
    """An endpoint that streams the asset named by the route's `asset_id` path parameter
    from Quillet, authenticated with the client's delivery key. It needs an `AsyncQuillet`.

    Registered with `methods=["GET", "HEAD"]`, other methods get the router's own 405."""
    if not isinstance(client, AsyncQuillet):  # pyright: ignore[reportUnnecessaryIsInstance]
        raise TypeError(
            f"asset_route needs an AsyncQuillet, not {type(client).__name__}; "
            "the route is async and must not block the event loop"
        )
    config = client.config

    async def asset(request: Request) -> Response:
        method = request.method
        asset_id = cast(str, request.path_params.get("asset_id", ""))
        plan = plan_request(config, method, asset_id, request.query_params, request.headers)
        if isinstance(plan, Answer):
            return _bare(plan)
        upstream = AsyncExitStack()
        try:
            res = await upstream.enter_async_context(
                client.stream(plan.method, plan.url, plan.headers)
            )
        except httpx.RequestError:
            await upstream.aclose()
            return _bare(BAD_GATEWAY)
        try:
            answer = plan_response(config, method, asset_id, res.status_code, res.headers)
            if not answer.send_body:
                await upstream.aclose()
                return _bare(answer)
            # Raw: Content-Length and Content-Encoding stay as the upstream sent them.
            body = cast(AsyncGenerator[bytes, None], res.aiter_raw())
            upstream.push_async_callback(body.aclose)
            return _Proxied(answer, body, upstream)
        except BaseException:
            await upstream.aclose()
            raise

    return asset

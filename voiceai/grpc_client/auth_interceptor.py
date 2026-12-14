from grpc.aio import UnaryUnaryClientInterceptor


class TalkoApiKeyClientInterceptor(UnaryUnaryClientInterceptor):
    """Attaches the shared console-core gRPC API key to every outgoing call,
    and applies a default deadline to any call that didn't set its own.

    No call site in this client passes ``timeout=`` today, so without this
    every RPC is unbounded: an unreachable/hung console-core blocks the
    caller forever instead of raising ``DEADLINE_EXCEEDED`` (an
    ``AioRpcError``, same as any other transport failure — callers already
    handle that via ``call_with_retry`` or their own try/except).
    """

    def __init__(self, api_key: str, default_timeout: float | None = None):
        self.api_key = api_key
        self.default_timeout = default_timeout

    async def intercept_unary_unary(self, continuation, call_details, request):
        metadata = list(call_details.metadata or [])
        metadata.append(("x-api-key", self.api_key))
        timeout = call_details.timeout if call_details.timeout is not None else self.default_timeout

        class _ClientCallDetails:
            def __init__(self):
                self.method = call_details.method
                self.timeout = timeout
                self.metadata = metadata
                self.credentials = getattr(call_details, "credentials", None)
                self.wait_for_ready = getattr(call_details, "wait_for_ready", None)
                self.compression = getattr(call_details, "compression", None)

        new_call_details = _ClientCallDetails()
        return await continuation(new_call_details, request)

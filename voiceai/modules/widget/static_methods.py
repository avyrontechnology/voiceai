"""Pure widget helpers: embed snippet rendering (AGENTS.md rule 1g).

No I/O, no clock, no imports beyond the module — deterministic and
unit-testable in isolation.
"""

from __future__ import annotations

__all__ = ["render_iframe_snippet", "render_react_snippet"]


def render_iframe_snippet(agent_id: str, secret: str, embed_base_url: str) -> str:
    """Render the raw-HTML embed snippet: one `<iframe>`, secret in the query string.

    Args:
        agent_id: The widget-enabled agent.
        secret: The current plaintext secret (shown once at mint/rotate time).
        embed_base_url: Origin serving the public embeddable page (the
            frontend's own origin, not this API's).

    Returns:
        A copy-pasteable `<iframe>` tag.

    The secret rides the URL *fragment* (`#...`), never the query string:
    fragments never leave the browser — not sent to the server, not carried
    in a `Referer` header if the embedded page ever loads a third-party
    resource — unlike a `?secret=` query param (same reasoning OAuth's
    implicit-flow token fragment used).
    """
    src = f"{embed_base_url}/widget/chat#agent={agent_id}&secret={secret}"
    return (
        f'<iframe src="{src}" '
        'style="width:380px;height:560px;border:0;border-radius:16px" '
        'title="Chat" allow="clipboard-write"></iframe>'
    )


def render_react_snippet(agent_id: str, secret: str, embed_base_url: str) -> str:
    """Render the React usage snippet: same iframe, as JSX.

    Args:
        agent_id: The widget-enabled agent.
        secret: The current plaintext secret (shown once at mint/rotate time).
        embed_base_url: Origin serving the public embeddable page.

    Returns:
        A copy-pasteable JSX fragment.

    The secret rides the URL fragment, not the query string (see
    `render_iframe_snippet`).
    """
    src = f"{embed_base_url}/widget/chat#agent={agent_id}&secret={secret}"
    return (
        "<iframe\n"
        f'  src="{src}"\n'
        '  style={{ width: 380, height: 560, border: 0, borderRadius: 16 }}\n'
        '  title="Chat"\n'
        '  allow="clipboard-write"\n'
        "/>"
    )

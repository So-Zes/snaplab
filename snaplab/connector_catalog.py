"""The services Settings > Connectors offers with a Connect button: official remote MCP servers with OAuth.

Checked on 2026-12-01 against each service's documentation and its public metadata (/.well-known/*); the sources are
in docs/connectors.md. "auth":
- "dynamic": SnapLab registers itself (Dynamic Client Registration or a Client ID Metadata Document). One click.
- "client": the service only accepts clients registered with it. The user creates an OAuth client once (the steps
  are in docs/connectors.md) and pastes its client ID and secret; then Connect works. "provider" shares one client
  between several servers of the same company (Gmail, Google Calendar and Google Drive).
- "metadata": the service accepts a Client ID Metadata Document only; it works when config
  `connectors.client_metadata_url` names a document on the public Internet (docs/connectors.md).

Left out on purpose: Figma (only clients on Figma's own list may connect), Square (its server uses the old SSE
transport, which SnapLab does not speak) and Spotify (no official server could be confirmed).
Any other MCP server address can be connected as "Another service" (connectors.start with a URL).
"""
from __future__ import annotations

CHECKED = "2026-12-01"

GOOGLE = {"issuer": "https://accounts.google.com",
          "authorization_endpoint": "https://accounts.google.com/o/oauth2/v2/auth",
          "token_endpoint": "https://oauth2.googleapis.com/token",
          "token_endpoint_auth_methods_supported": ["client_secret_post", "client_secret_basic"],
          # Google gives a refresh token only for offline access asked with consent.
          "extra": {"access_type": "offline", "prompt": "consent"}}

CATALOG: list[dict] = [
    # -------- mail, calendar and files
    {"id": "gmail", "name": "Gmail", "category": "mail", "url": "https://gmailmcp.googleapis.com/mcp/v1",
     "auth": "client", "provider": "google", "oauth": GOOGLE,
     "about": "The user's Gmail: search, read, draft and send mail",
     "docs": "https://developers.google.com/workspace/guides/configure-mcp-servers"},
    {"id": "gcalendar", "name": "Google Calendar", "category": "calendar", "url": "https://calendarmcp.googleapis.com/mcp/v1",
     "auth": "client", "provider": "google", "oauth": GOOGLE,
     "about": "The user's Google Calendar: events, free time, create and change events",
     "docs": "https://developers.google.com/workspace/guides/configure-mcp-servers"},
    {"id": "gdrive", "name": "Google Drive", "category": "files", "url": "https://drivemcp.googleapis.com/mcp/v1",
     "auth": "client", "provider": "google", "oauth": GOOGLE,
     "about": "Files in the user's Google Drive",
     "docs": "https://developers.google.com/workspace/guides/configure-mcp-servers"},
    {"id": "workiq", "name": "Microsoft 365 (Work IQ)", "category": "mail", "url": "https://workiq.svc.cloud.microsoft/mcp",
     "auth": "client", "note": "work_account",
     "about": "Work or school Microsoft 365: mail, calendar, files and chats",
     "docs": "https://learn.microsoft.com/en-us/azure/foundry/agents/how-to/tools/work-iq"},
    {"id": "dropbox", "name": "Dropbox", "category": "files", "url": "https://mcp.dropbox.com/mcp", "auth": "dynamic",
     "about": "Files in the user's Dropbox", "docs": "https://mcp.dropbox.com/mcp", "verified": "metadata"},
    {"id": "box", "name": "Box", "category": "files", "url": "https://mcp.box.com", "auth": "client", "note": "admin",
     "about": "Files in Box", "docs": "https://developer.box.com/guides/box-mcp/remote/"},
    # -------- notes and work
    {"id": "notion", "name": "Notion", "category": "work", "url": "https://mcp.notion.com/mcp", "auth": "dynamic",
     "about": "The user's Notion pages and databases",
     "docs": "https://developers.notion.com/guides/mcp/build-mcp-client"},
    {"id": "linear", "name": "Linear", "category": "work", "url": "https://mcp.linear.app/mcp", "auth": "dynamic",
     "about": "Issues and projects in Linear", "docs": "https://linear.app/docs/mcp"},
    {"id": "atlassian", "name": "Atlassian (Jira, Confluence)", "category": "work", "url": "https://mcp.atlassian.com/v1/mcp",
     "auth": "dynamic", "note": "pc_signin",
     "about": "Jira issues and Confluence pages",
     "docs": "https://support.atlassian.com/security-and-access-policies/docs/available-atlassian-rovo-mcp-server-domains/"},
    {"id": "asana", "name": "Asana", "category": "work", "url": "https://mcp.asana.com/v2/mcp", "auth": "client",
     "about": "Tasks and projects in Asana", "docs": "https://developers.asana.com/docs/integrating-with-asanas-mcp-server"},
    {"id": "slack", "name": "Slack", "category": "work", "url": "https://mcp.slack.com/mcp", "auth": "client",
     "note": "slack_internal", "about": "Messages and channels in Slack",
     "docs": "https://docs.slack.dev/ai/slack-mcp-server/"},
    {"id": "monday", "name": "monday.com", "category": "work", "url": "https://mcp.monday.com/mcp", "auth": "dynamic",
     "about": "Boards and items in monday.com", "docs": "https://mcp.monday.com/mcp", "verified": "metadata"},
    {"id": "clickup", "name": "ClickUp", "category": "work", "url": "https://mcp.clickup.com/mcp", "auth": "dynamic",
     "note": "no_refresh", "about": "Tasks and docs in ClickUp", "docs": "https://mcp.clickup.com/mcp", "verified": "metadata"},
    {"id": "todoist", "name": "Todoist", "category": "work", "url": "https://ai.todoist.net/mcp", "auth": "dynamic",
     "about": "The user's Todoist tasks", "docs": "https://ai.todoist.net/mcp", "verified": "metadata"},
    {"id": "airtable", "name": "Airtable", "category": "work", "url": "https://mcp.airtable.com", "auth": "dynamic",
     "about": "Bases and records in Airtable", "docs": "https://mcp.airtable.com", "verified": "metadata"},
    {"id": "intercom", "name": "Intercom", "category": "work", "url": "https://mcp.intercom.com/mcp", "auth": "dynamic",
     "about": "Conversations and contacts in Intercom", "docs": "https://mcp.intercom.com/mcp", "verified": "metadata"},
    {"id": "zapier", "name": "Zapier", "category": "work", "url": "https://mcp.zapier.com/api/mcp/mcp", "auth": "dynamic",
     "about": "Actions in the apps the user connected in Zapier",
     "docs": "https://docs.zapier.com/mcp/get-started/authentication"},
    # -------- development
    {"id": "github", "name": "GitHub", "category": "dev", "url": "https://api.githubcopilot.com/mcp/", "auth": "client",
     "token_ok": True, "about": "Repositories, issues and pull requests on GitHub",
     "docs": "https://github.com/github/github-mcp-server/blob/main/docs/host-integration.md"},
    {"id": "sentry", "name": "Sentry", "category": "dev", "url": "https://mcp.sentry.dev/mcp", "auth": "dynamic",
     "about": "Errors and issues in Sentry", "docs": "https://docs.sentry.io/ai/mcp/"},
    {"id": "cloudflare", "name": "Cloudflare", "category": "dev", "url": "https://mcp.cloudflare.com/mcp", "auth": "dynamic",
     "about": "The user's Cloudflare account",
     "docs": "https://developers.cloudflare.com/agents/model-context-protocol/mcp-servers-for-cloudflare"},
    {"id": "vercel", "name": "Vercel", "category": "dev", "url": "https://mcp.vercel.com", "auth": "metadata",
     "about": "Projects and deployments on Vercel", "docs": "https://vercel.com/docs/mcp/vercel-mcp"},
    {"id": "huggingface", "name": "Hugging Face", "category": "dev", "url": "https://huggingface.co/mcp?login",
     "auth": "dynamic", "about": "Models, datasets and Spaces on Hugging Face",
     "docs": "https://huggingface.co/docs/hub/en/hf-mcp-server"},
    # -------- business and design
    {"id": "stripe", "name": "Stripe", "category": "business", "url": "https://mcp.stripe.com", "auth": "dynamic",
     "note": "stripe_14days", "about": "Payments and customers in Stripe", "docs": "https://docs.stripe.com/mcp"},
    {"id": "paypal", "name": "PayPal", "category": "business", "url": "https://mcp.paypal.com/mcp", "auth": "dynamic",
     "about": "PayPal business tools", "docs": "https://mcp.paypal.com/mcp", "verified": "metadata"},
    {"id": "canva", "name": "Canva", "category": "design", "url": "https://mcp.canva.com/mcp", "auth": "dynamic",
     "about": "Designs in Canva", "docs": "https://www.canva.dev/docs/mcp/"},
    {"id": "webflow", "name": "Webflow", "category": "design", "url": "https://mcp.webflow.com/mcp", "auth": "dynamic",
     "about": "Sites and CMS in Webflow", "docs": "https://mcp.webflow.com/mcp", "verified": "metadata"},
    {"id": "wix", "name": "Wix", "category": "design", "url": "https://mcp.wix.com/mcp", "auth": "dynamic",
     "about": "Sites in Wix", "docs": "https://mcp.wix.com/mcp", "verified": "metadata"},
]

BY_ID = {e["id"]: e for e in CATALOG}
CATEGORIES = ("mail", "calendar", "files", "work", "dev", "business", "design")


def get(service: str) -> dict | None:
    """A catalog entry by id or by name (any case)."""
    key = str(service or "").strip().lower()
    if key in BY_ID:
        return BY_ID[key]
    return next((e for e in CATALOG if e["name"].lower() == key or e["name"].lower().split(" (")[0] == key), None)

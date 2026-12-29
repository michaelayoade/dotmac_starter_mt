# Website chat connector: sources

Looked at before the dossier of `dotmac-connector-webchat` (written after the
package, which is new code and ports none of the below).

- Sub `c7707880232c9298ef89c24a1aea66d35bd3a1e6`: a website chat.
  `app/api/chat_widget.py` starts an anonymous chat only for the one address in
  the setting `fiber_chat_allowed_origin`; `app/services/team_inbox_widget.py`
  holds the sessions and messages; signed-in customers come with a token.
  Whether it runs in production was not checked.
- ERP `74fa788ae562905e4c8a1fcd46616585e4bf7694`: no website chat found
  (searched for "chat widget" and "webchat" in `app`, `static`, `templates`).

The connector holds one thing: the list of websites that may show the window.
Conversations, sessions and limits belong to `dotmac-inbox`. When Sub takes the
module, its origin setting and its own widget routes are retired.

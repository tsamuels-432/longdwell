"""The Ask page's AI assistant: a question in plain English becomes SQL, a result and a drawn answer.

    config    configs/assistant.yaml (model, limits), read per request
    keys      the OpenRouter key from .env, read per request, never logged or returned
    llm       one OpenRouter chat-completions call that returns JSON plus its token count and cost
    context   what the model is told: the selected dataset's schema, table notes, sample queries
    spec      the constrained layout the model may answer with (stat cards, table, charts, note)
    pipeline  question -> SQL -> run (the SQL window's own read-only path and guards) -> layout
    store     conversations, pinned answers and the spend ledger as JSON under data/assistant/

The model never sends code or HTML: only SQL (run with readonly=1 as `analyst`, through
`console.api.routers.sql.post_query`) and a layout validated against `spec.UiSpec`.
"""

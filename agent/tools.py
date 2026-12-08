"""
agent/tools.py
Tool schemas advertised to the LLM, in Anthropic's {name, description,
input_schema} shape; agent_loop.to_ollama_tools() converts them for Ollama.

Keep descriptions honest: the model can't tell when a schema promises
something the implementation ignores.

Adding a tool = add its schema here + its function in tool_executor.TOOL_MAP.
"""

TOOLS: list[dict] = [
    {
        "name": "find_items",
        "description": (
            "Search MOJO's rental articles in easyJOB by name or item number "
            "(e.g. 'Bauzaun', 'barrier', 'Stuhl', '1004626.00'). Returns item number, name, "
            "category and the company-wide total owned. It does NOT give numbers per site "
            "and does NOT give availability — use stock_by_site or check_inventory for that."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Part of the article name or number"},
                "limit": {"type": "integer", "description": "Max results (default 10)", "default": 10},
            },
            "required": ["query"],
        },
    },
    {
        "name": "stock_by_site",
        "description": (
            "How many units of ONE article each MOJO site (depot) holds, and how many of "
            "them are free today. No dates needed. Use this for 'how many do we have', "
            "'on each site', 'per depot'. For a future period use check_inventory instead. "
            "If the article name is ambiguous it returns candidates — ask the user to pick one."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "item": {"type": "string", "description": "Item number (e.g. 1004626.00) or exact article name"},
                "site": {"type": "string", "description": "Optional site or country filter, e.g. 'Pyrbaum' or 'DE'"},
            },
            "required": ["item"],
        },
    },
    {
        "name": "check_inventory",
        "description": (
            "Check how many units of ONE article are free at each MOJO site (depot) for a "
            "date range, using easyJOB's own availability calculation (after confirmed jobs, "
            "offers and workshop). Returns per-site availability, the best site, the total "
            "across sites, and the confirmed jobs using the article in that period. "
            "If the article name is ambiguous it returns candidates — ask the user to pick one."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "item": {"type": "string", "description": "Item number or exact article name (from find_items)"},
                "quantity_needed": {"type": "integer", "description": "Number of units required"},
                "start_date": {"type": "string", "description": "First day needed, YYYY-MM-DD"},
                "end_date": {"type": "string", "description": "Last day needed, YYYY-MM-DD"},
                "site": {"type": "string", "description": "Optional site or country filter, e.g. 'Pyrbaum', 'Köln' or 'DE'"},
            },
            "required": ["item", "quantity_needed", "start_date", "end_date"],
        },
    },
    {
        "name": "list_sites",
        "description": "List all MOJO sites (depots) in easyJOB. Use when the user asks which sites or depots exist.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_ticket",
        "description": (
            "Look up ONE existing Freshdesk ticket live by its number and return its current "
            "status, priority, requester, custom fields and latest conversation messages. "
            "Ticket numbers are plain whole numbers (e.g. 1107, '#1029'). Numbers with a dot "
            "or comma such as 1004626.00 are ARTICLE numbers, not tickets — never pass them here. "
            "For the newest tickets use list_recent_tickets; for similar past jobs by topic "
            "use search_past_tickets."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "ticket_id": {"type": "integer", "description": "Freshdesk ticket number, digits only, e.g. 1107"},
            },
            "required": ["ticket_id"],
        },
    },
    {
        "name": "list_recent_tickets",
        "description": (
            "The newest Freshdesk tickets, newest first (number, subject, status, requester, "
            "created time). Use for 'latest ticket', 'newest requests', 'what came in today'. "
            "Then use get_ticket for the full details of one of them."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "description": "How many tickets (default 5, max 30)", "default": 5},
                "status": {"type": "string", "description": "Optional filter: Open, Pending, Resolved or Closed"},
            },
        },
    },
    {
        "name": "search_past_tickets",
        "description": (
            "Search MOJO's past Freshdesk tickets by topic to find similar jobs, "
            "customer history, pricing references and logistics patterns."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Natural language search, e.g. 'music festival Munich barriers'"},
                "top_k": {"type": "integer", "description": "Number of results to return (default 3)", "default": 3},
            },
            "required": ["query"],
        },
    },
]

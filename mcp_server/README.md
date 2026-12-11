# Challan Check MCP server (Claude Desktop)

Ask Claude about PF and ESIC compliance in plain language, for example:

- "What was PF and ESIC compliance for Aug 2026?"
- "Which vendors have the biggest ESIC shortfall this month?"
- "Show Ahmedabad 3's line items for Aug 2026."
- "List employees not in the ESIC ECR for Yashika at Surat 2."

The server is **read-only**: it reads results from a running Challan Check app and never saves, links or deletes anything.
UAN and ESIC IP numbers are masked to the last 4 digits unless you ask for full numbers.

## Tools

| Tool | What it returns |
|---|---|
| `list_months` | Months of service with data, line items and saved results per month |
| `compliance_overview` | Headline PF and ESIC figures, coverage, worst locations and vendors |
| `vendor_compliance` | PF and ESIC figures per vendor, worst first |
| `location_compliance` | Each location with its vendor line items and their results |
| `employee_issues` | Employee-wise problems (short paid, not in ECR, no ID), filterable |

Months are **months of service** ("Aug 2026" means wages for August, billed in September).

## Set up on a PC

1. The Challan Check app must be running somewhere this PC can reach, for example `http://172.16.1.232:8000`.
   If the app has an `ACCESS_KEY`, get it from whoever runs the app.
2. Install Python 3.11 or newer, then in this folder:

   ```
   python -m venv .venv
   .venv\Scripts\python -m pip install -r requirements.txt
   ```

3. In Claude Desktop, open **Settings → Developer → Edit Config** and add this under `mcpServers`
   (change the paths to where this folder is):

   ```json
   "challan-check": {
     "command": "C:/path/to/mcp_server/.venv/Scripts/python.exe",
     "args": ["C:/path/to/mcp_server/challan_mcp.py"],
     "env": { "CC_URL": "http://172.16.1.232:8000", "CC_ACCESS_KEY": "the app's access key" }
   }
   ```

4. Quit Claude Desktop fully (system tray → Quit) and open it again. "challan-check" appears under the tools (🔨) button.

For Claude Code: `claude mcp add challan-check --env CC_URL=http://172.16.1.232:8000 --env CC_ACCESS_KEY=... -- C:/path/to/.venv/Scripts/python.exe C:/path/to/challan_mcp.py`

## Data note

What a tool returns is sent to Claude as part of the chat. The summary tools return only counts and amounts;
`employee_issues` returns employee names and codes. Use a company Claude account (Team / Enterprise) for this.

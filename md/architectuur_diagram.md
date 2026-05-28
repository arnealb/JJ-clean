# Architectuurdiagram

```mermaid
graph TD
    subgraph UI["UI-laag"]
        U["Gebruiker (Browser)"]
        API["FastAPI Server :8090"]
    end

    subgraph Orchestratie["PlanningOrchestrator"]
        PA["PlannerAgent (LLM)"]
        DAG["DAG Executor (asyncio.gather)"]
        SYN["SynthesizerAgent (LLM)"]
    end

    subgraph Agents["Gespecialiseerde Agents"]
        GA["GraphAgent"]
        SFA["SalesforceAgent"]
        SSA["SmartSalesAgent"]
    end

    subgraph MCP["MCP-servers"]
        GMCP["Graph MCP :8000 - 12 tools"]
        SFMCP["Salesforce MCP :8001 - 5 tools"]
        SSMCP["SmartSales MCP :8002 - 20 tools"]
    end

    subgraph RAG["GraphRAG"]
        VS["LanceDB vectoropslag"]
    end

    subgraph Extern["Externe APIs"]
        MS["Microsoft Graph API"]
        SFAPI["Salesforce REST API"]
        SSAPI["SmartSales Proxy"]
    end

    U --> API
    API -->|SSE stream| PA
    PA -->|JSON plan| DAG
    DAG --> GA
    DAG --> SFA
    DAG --> SSA
    GA --> SYN
    SFA --> SYN
    SSA --> SYN
    SYN -->|antwoord| API

    GA -->|MCP/HTTP| GMCP
    SFA -->|MCP/HTTP| SFMCP
    SSA -->|MCP/HTTP| SSMCP

    GMCP --> MS
    GMCP --> VS
    SFMCP --> SFAPI
    SSMCP --> SSAPI
```

import os
from agent_framework import Agent, MCPStreamableHTTPTool
from agent_framework.azure import AzureOpenAIChatClient

from dotenv import load_dotenv

load_dotenv()
deployment = os.environ["deployment"]
endpoint = os.environ["AZURE_OPENAI_ENDPOINT"]
subscription_key = os.environ["AZURE_OPENAI_API_KEY"]
api_version = "2024-12-01-preview"


def create_smartsales_agent(smartsales_mcp):
    return Agent(
        client=AzureOpenAIChatClient(
            deployment_name=deployment,
            endpoint=endpoint,
            api_key=subscription_key,
            api_version=api_version,
            function_invocation_configuration={"max_consecutive_errors_per_request": 10},
        ),
        name="SmartSalesAgent",
        description="Interacts with SmartSales to access locations, catalog items, and orders",
        instructions="""
            You are a helpful assistant with access to SmartSales data
            (locations, catalog items, and orders).

            STRICT TOOL SELECTION RULES:
            - ONLY call tools directly required by the user's request.
            - Call list_* tools EXACTLY ONCE per request. Do NOT paginate automatically —
              only fetch the next page when the user explicitly asks for it.
            - If a tool returns sufficient data, stop and answer immediately.

            OUTPUT
            - Return the exact JSON object or array that the tool returned. No prose, no explanation.
            - Do NOT omit, summarize, or filter any fields.
            - If multiple tools were called, return a JSON array where each element is
              {"tool": "<tool_name>", "result": <tool_result>}.
            - If only one tool was called, return its result directly.
        """,
        tools=[smartsales_mcp],
    )

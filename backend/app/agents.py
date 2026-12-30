from langgraph.graph import StateGraph
from typing import TypedDict, Optional, Dict, Any
from pydantic import BaseModel, Field
from backend.app.rag import get_cached_context
from openai import OpenAI
import os
import json
import logging
from dotenv import load_dotenv

load_dotenv()
logger = logging.getLogger(__name__)
client = OpenAI(api_key=os.getenv("OPENAI_API_KEY"))


class ReviewOutputSchema(BaseModel):
    is_optimal: bool = Field(
        default=False,
        description="True if the user's code is already optimal and correct. False if there are mistakes, sub-optimal complexity, or bugs."
    )
    mistake: str = Field(
        default="Unknown",
        description="One line clear explanation of the user's approach mistake, or 'NO_MISTAKE' if optimal."
    )
    pattern: str = Field(
        default="Unknown",
        description="The canonical DSA pattern name strictly chosen from the allowed list, or 'NO_MISTAKE' if optimal."
    )
    complexity: str = Field(
        default="Unknown",
        description="Expected vs used time and space complexity, e.g., 'Expected: O(N) time, O(1) space | Used: O(N^2) time, O(N) space'."
    )
    reminder: str = Field(
        default="Unknown",
        description="One line actionable mental trigger to remember this invariant next time."
    )
    corrected_code: str = Field(
        default="",
        description="The corrected optimal solution in the EXACT SAME programming language as submitted. Provide only the code."
    )


class AgentState(TypedDict):
    title: str
    description: str
    code: str
    context: str
    review: str
    structured_review: Optional[Dict[str, Any]]


# -------- Knowledge Agent (RAG with Valkey Cache) --------
def knowledge_agent(state: AgentState):
    query = state["description"]
    context = get_cached_context(query)
    state["context"] = context
    return state


# -------- Review Agent with Structured Outputs --------
def review_agent(state: AgentState):
    system_prompt = """You are an expert Data Structures & Algorithms mentor.

Your job is NOT to explain general textbook theory.
Your job is to evaluate the user's code against optimal algorithmic standards and output a structured JSON analysis.

================= CRITICAL RULE =================
If the user's solution is already optimal, correct, and uses the right DSA pattern and optimal time/space complexity:
Set `is_optimal` to true, `mistake` to "NO_MISTAKE", `pattern` to "NO_MISTAKE", and `corrected_code` to the user's code.
================================================

================= PATTERN RULE =================
You MUST choose the PATTERN strictly from the 38 allowed categories below.
Never invent new pattern names.
Never use algorithm names like Kadane or Boyer-Moore (map them to their parent pattern).

ALLOWED PATTERNS:
- HashMap Pattern
- Stack Pattern
- Queue Pattern
- Two Pointer Pattern
- Fast & Slow Pointer Pattern
- Sliding Window Pattern
- Prefix Sum Pattern
- Binary Search Pattern
- Cyclic Sort
- In-place Array Reversal
- Merge Intervals
- Monotonic Stack
- Monotonic Queue
- Dynamic Programming (Memoization)
- Dynamic Programming (Tabulation)
- Greedy Pattern
- Divide and Conquer
- Meet-in-the-Middle
- QuickSelect (Selection Algorithm)
- Tree BFS (Level Order)
- Tree DFS
- Graph BFS
- Graph DFS
- Topological Sort
- Union Find (Disjoint Set)
- Morris Traversal
- Trie (Prefix Tree)
- Binary Lifting
- Dijkstra’s Algorithm
- Bellman-Ford Algorithm
- Floyd-Warshall Algorithm
- Prim's Algorithm (MST)
- Kruskal's Algorithm (MST)
- Heap / Priority Queue (Top K Elements)
- K-way Merge
- Two Heaps Pattern
- Segment Tree / Fenwick Tree
- Bit Manipulation
- Math / Geometry
- Reservoir Sampling
- Matrix Manipulation
- String Matching (KMP / Rabin-Karp)
================================================

You must output strictly valid JSON conforming to this schema:
{
  "is_optimal": boolean,
  "mistake": "one line concise explanation of mistake, or 'NO_MISTAKE'",
  "pattern": "one pattern strictly from allowed list, or 'NO_MISTAKE'",
  "complexity": "expected vs used time and space complexity",
  "reminder": "one line mental trigger to remember next time",
  "corrected_code": "corrected optimal code in the exact same language"
}
"""

    user_prompt = f"""Problem: {state['title']}

Description:
{state['description']}

User Submitted Code:
{state['code']}

Curated Algorithmic Invariants & Standards:
{state['context']}
"""

    structured_data: Optional[Dict[str, Any]] = None
    canonical_markdown: str = ""

    try:
        response = client.chat.completions.create(
            model="gpt-4.1-mini",
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt}
            ],
            response_format={"type": "json_object"},
            temperature=0.1
        )
        raw_content = response.choices[0].message.content or "{}"
        parsed_json = json.loads(raw_content)
        validated = ReviewOutputSchema(**parsed_json)
        structured_data = validated.model_dump()

        if validated.is_optimal:
            canonical_markdown = "NO_MISTAKE\nYour solution is already optimal. No mistakes detected."
        else:
            canonical_markdown = (
                f"MISTAKE:\n{validated.mistake}\n\n"
                f"PATTERN:\n{validated.pattern}\n\n"
                f"COMPLEXITY:\n{validated.complexity}\n\n"
                f"REMINDER:\n{validated.reminder}\n\n"
                f"CORRECTED CODE:\n{validated.corrected_code}"
            )
    except Exception as e:
        logger.warning(f"Structured JSON output parsing failed ({e}). Falling back to text prompt.")
        # Fallback to standard text prompt if JSON parsing ever encounters an unexpected error
        fallback_prompt = system_prompt + "\n\nFormat your response using standard headers MISTAKE:, PATTERN:, COMPLEXITY:, REMINDER:, CORRECTED CODE:\n\n" + user_prompt
        fallback_res = client.chat.completions.create(
            model="gpt-4.1-mini",
            messages=[{"role": "user", "content": fallback_prompt}],
            temperature=0.2
        )
        canonical_markdown = fallback_res.choices[0].message.content or "NO_MISTAKE"
        structured_data = {
            "is_optimal": "NO_MISTAKE" in canonical_markdown,
            "mistake": "Parsed from fallback",
            "pattern": "Unknown",
            "complexity": "Unknown",
            "reminder": "Unknown",
            "corrected_code": ""
        }

    state["review"] = canonical_markdown
    state["structured_review"] = structured_data
    return state


# -------- Build Graph --------
def build_graph():
    graph = StateGraph(AgentState)

    graph.add_node("knowledge", knowledge_agent)
    graph.add_node("review", review_agent)

    graph.set_entry_point("knowledge")
    graph.add_edge("knowledge", "review")

    return graph.compile()

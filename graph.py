# ---------- Imports ----------
from prompts import *
from config import *
from db_tools import *
import re
from langchain_core.messages import SystemMessage, HumanMessage, RemoveMessage, ToolMessage, AIMessage 
from langgraph.graph import START, END, StateGraph, MessagesState
from langgraph.prebuilt import tools_condition, ToolNode
from langgraph.checkpoint.memory import MemorySaver
from pydantic import BaseModel, Field

# Flow: detect_language -> assistant <-> tools -> translate -> validator
#       -> (fail: back to assistant | pass: suggest) -> summarize (after N turns) -> END


# ---------- Tool list ----------
tools = [sql_db_list_tables, sql_db_schema, sql_db_query_paged, sql_db_next_page, sql_db_query_checker] 

# Define LLM with bound tools
llm_with_tools = llm.bind_tools(tools)


# ---------- State and language detection ----------
class State(MessagesState):
    summary: str
    language: str  # "en", "ar" or "mixed"; set once per user turn

_ARABIC = re.compile(r"[\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF\uFB50-\uFDFF\uFE70-\uFEFF]")
_LATIN = re.compile(r"[A-Za-z]")

def detect_language(text: str, previous: str = "en") -> str:
    """'ar', 'en' or 'mixed' from the scripts present. No letters at all
    (digits, emoji) keeps the previous turn's language."""
    has_ar = bool(_ARABIC.search(text))
    has_en = bool(_LATIN.search(text))
    if has_ar and has_en:
        return "mixed"
    if has_ar:
        return "ar"
    if has_en:
        return "en"
    return previous

def last_user_text(messages) -> str:
    # skip the injected reviewer messages, same convention as summarizer
    for m in reversed(messages):
        if isinstance(m, HumanMessage) and not str(m.content).startswith("[Reviewer]"):
            return str(m.content)
    return ""

def detect_language_node(state: State):
    previous = state.get("language") or "en"
    lang = detect_language(last_user_text(state["messages"]), previous)
    return {"language": lang}

LANGUAGE_NOTES = {
    "en": "Reply language: English.",
    "ar": "Reply language: Arabic.",
    "mixed": (
        "Reply language: the user's message contains both Arabic and English. "
        "Answer each part in the language it was written in. If it is one sentence "
        "in one language that only contains a name or term from the other, use that "
        "sentence's language."
    ),
} 


# ---------- Assistant node ----------
def assistant(state: State):
    summary = state.get("summary", "")
    system_messages = [sys_prompt]
    if summary:
        system_messages.append(
            SystemMessage(content=f"Summary of conversation earlier: {summary}")
        )
    language_note = SystemMessage(content=LANGUAGE_NOTES[state.get("language") or "en"])
    return {"messages": [llm_with_tools.invoke(system_messages + state["messages"] + [language_note])]}


# ---------- Summarizer: keeps the last turns, summarizes older ones ----------
# How many full user turns to keep verbatim. Everything older gets summarized.
N_KEEP_TURNS = 5

def summarize_conversation(state: State):
    summary = state.get("summary", "")
    messages = state["messages"]

    # Indices of real user turns (exclude the reviewer's injected HumanMessage)
    human_indices = [
        i for i, m in enumerate(messages)
        if isinstance(m, HumanMessage) and not m.content.startswith("[Reviewer]")
    ]

    if len(human_indices) <= N_KEEP_TURNS:
        return {}

    # Cut AT a real HumanMessage — guarantees no tool call / ToolMessage is split
    cut_index = human_indices[-N_KEEP_TURNS]
    to_summarize = messages[:cut_index]
    kept = messages[cut_index:]

    # ---- decide what tool noise / reviewer noise to strip from KEPT turns ----
    strip_ids = set()
    for i, m in enumerate(kept):
        # (a) Strip tool outputs
        if isinstance(m, ToolMessage):
            strip_ids.add(m.id)
            continue

        # (b) Strip AI messages that only exist to request tool calls
        if isinstance(m, AIMessage) and m.tool_calls:
            strip_ids.add(m.id)
            continue

        # (c) Strip [Reviewer] messages AND the rejected AI response right before them
        if isinstance(m, HumanMessage) and m.content.startswith("[Reviewer]"):
            strip_ids.add(m.id)
            if (
                i > 0
                and isinstance(kept[i - 1], AIMessage)
                and not kept[i - 1].tool_calls
            ):
                strip_ids.add(kept[i - 1].id)

    # ---- Summarize the old turns ----
    if summary:
        prompt = (
            f"This is summary of the conversation to date: {summary}\n\n"
            '''Extend the summary by taking into account the new messages above,
            do not provide any commentary, only summarize. Do not delete information 
            from the old summary.'''
        )
    else:
        prompt = '''Create a summary of the conversation above; do not provide any extra commentary,
        only summarize.'''

    response = llm.invoke(to_summarize + [HumanMessage(content=prompt)])

    # ---- Delete old turns + stripped noise ----
    delete_messages = [RemoveMessage(id=m.id) for m in to_summarize]
    delete_messages += [RemoveMessage(id=i) for i in strip_ids]

    return {"summary": response.content, "messages": delete_messages}


# ---------- Reviewer: checks the answer before it is shown ----------

def validator(state: State):
    last = state["messages"][-1]
    if last.tool_calls:  # tool-call turn, nothing to judge yet
        return {}
    prompt = f"""{check_prompt.content}

Draft answer:
\"\"\"{last.content}\"\"\""""
    result = llm.invoke(prompt).content.strip()
    if result.upper().startswith("PASS"):
        return {}
    return {"messages": [HumanMessage(content=f"[Reviewer] {result} rewrite your response to address this feedback and strictly follow the system instructions.")]}


# ---------- Routing after the reviewer and after the suggestions ----------
def route_after_check(state: State):
    # FAIL branch: reviewer injected a HumanMessage -> back to assistant
    if isinstance(state["messages"][-1], HumanMessage):
        return "assistant"
    return "suggest"        # PASS branch
 
 
def route_after_suggest(state: State):
    turn_count = sum(
        1 for m in state["messages"]
        if isinstance(m, HumanMessage) and not m.content.startswith("[Reviewer]")
    )
    return "summarize" if turn_count > N_KEEP_TURNS else END


# ---------- Translation: puts the reply in the user's language ----------
# Runs after the assistant. Does nothing if the reply is already in the user's language.
# It only uses the original tools, so it never touches the saved list.

TARGET = {"en": "English", "ar": "Gulf Arabic"}

def needs_translation(reply, expected):
    if expected == "ar":
        return bool(_LATIN.search(reply))    # any English letter in an Arabic reply
    if expected == "en":
        return bool(_ARABIC.search(reply))   # any Arabic letter in an English reply
    return False                             # the user mixed languages: nothing to enforce

translator_tools = [sql_db_list_tables, sql_db_schema, sql_db_query_checker, sql_db_query]
translator_tools_by_name = {t.name: t for t in translator_tools}   # to run whichever tool the model asks for

# Translator model, with the lookup tools
translator_with_tools = llm.bind_tools(translator_tools)

def translate_node(state: State):
    last = state["messages"][-1]                # the assistant's final reply
    language = state.get("language") or "en"    # language detected from the user's message
    if not needs_translation(last.content, language):
        return {}                               # already correct: no extra LLM call

    messages = [
        SystemMessage(content=translate_prompt.format(target=TARGET[language])),
        HumanMessage(content=last.content),
    ]
    try:
        for _ in range(8):                      # up to 4 rounds of lookups
            translator = translator_with_tools.invoke(messages)
            if not translator.tool_calls:       # no more lookups: this is the translation
                return {"messages": [AIMessage(content=translator.content.strip(), id=last.id)]}  # same id = replaces the reply
            messages.append(translator)
            for call in translator.tool_calls:  # run each lookup and hand the result back
                result = translator_tools_by_name[call["name"]].invoke(call["args"])
                messages.append(ToolMessage(content=str(result), tool_call_id=call["id"]))
    except Exception:
        pass
    return {}  # failure or out of rounds: the original reply is sent


# ---------- Follow-up suggestions ----------
max_suggestions = 3
 
# ID columns are left out on purpose so IDs never show up in suggested questions.
# Keep in sync with your real tables.
SCHEMA = """Investors: risk_profile, investment_objective, investment_horizon, total_assets
Funds: fund_name, fund_category, risk_level, minimum_investment, historical_return, volatility
Investor_Portfolios (the funds the investor holds): units, allocation_percentage, current_value
Transactions (the investor's transactions in funds): transaction_type, amount, transaction_date"""
 
suggest_label = {
    "en": "You could also ask:",
    "ar": "تقدر تسألني بعد:",
}
 
class Suggestions(BaseModel):
    questions: list[str] = Field(default_factory=list)
 
suggestor = llm.with_structured_output(Suggestions)
 
# Suggestion node: adds follow-up questions to the reply
def suggest_node(state: State):
    messages = state["messages"]
    last = messages[-1]                                  # the final, validated reply
    language = state.get("language") or "en"
    try:
        result = suggestor.invoke([
            SystemMessage(content=suggest_prompt.format(
                max_n=max_suggestions,
                schema=SCHEMA,
                language_note=LANGUAGE_NOTES[language],
            )),
            HumanMessage(content=f"User message:\n{last_user_text(messages)}\n\nAssistant reply:\n{last.content}"),
        ])
    except Exception:
        return {}                                        # a failed suggestion call must never cost the user their answer
 
    questions = [q.strip() for q in result.questions
                 if q.strip() and not needs_translation(q, language)][:max_suggestions]   # drops wrong-script items
    if not questions:
        return {}
 
    label = suggest_label.get(language, suggest_label["en"])    # "mixed" falls back to English
    text = f"{last.content}\n\n{label}\n" + "\n".join(f"- {q}" for q in questions)
    return {"messages": [AIMessage(content=text, id=last.id)]}  # same id = replaces the reply


# ---------- Graph: nodes and edges ----------
builder = StateGraph(State)
builder.add_node("detect_language", detect_language_node)
builder.add_node("assistant", assistant)
builder.add_node("tools", ToolNode(tools))
builder.add_node("translate", translate_node)
builder.add_node("validator", validator)
builder.add_node("summarize", summarize_conversation)
builder.add_node("suggest", suggest_node)

builder.add_edge(START, "detect_language")
builder.add_edge("detect_language", "assistant")
builder.add_conditional_edges(
    "assistant",tools_condition,
    {"tools":"tools", END:"translate"}
)
builder.add_edge("translate", "validator")
builder.add_conditional_edges(
    "validator", route_after_check,
    {"assistant": "assistant", "suggest": "suggest"}
)
builder.add_conditional_edges(
    "suggest", route_after_suggest,
    {"summarize": "summarize", END: END}
)
builder.add_edge("tools", "assistant")
builder.add_edge("summarize", END)

# Compile the graph (conversation history is kept in memory)
memory = MemorySaver()
graph = builder.compile(checkpointer=memory)

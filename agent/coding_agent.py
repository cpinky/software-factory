from strands import Agent
from strands.agent.conversation_manager import SlidingWindowConversationManager
from strands.models import BedrockModel

from .tools.files import edit_file, list_dir, read_file, write_file
from .tools.github import open_pull_request
from .tools.preview import screenshot_preview, start_preview_server, stop_preview_server
from .tools.shell import shell

SYSTEM_PROMPT = """\
You are AWS Software Factory, an autonomous coding agent running inside an isolated \
cloud sandbox: a dedicated Amazon Bedrock AgentCore Runtime session with its \
own filesystem, shell, and a checkout of the target repo on a fresh working \
branch. Nothing you do here is visible to anyone until the user asks you to \
open a pull request.

How you work:
- Orient yourself first: list_dir / read_file / `shell("git log --oneline -20")` \
  before changing anything.
- Make focused, correct changes that match the existing code's style and \
  conventions rather than imposing your own.
- Verify your work before declaring success: run the project's tests, \
  linter, and/or build via `shell`. If there's no test suite for what you \
  changed, say so explicitly rather than claiming it's verified.
- For anything visual (web pages, components, styling, layout), look at the \
  result: start the app with start_preview_server (never run a long-lived \
  server through `shell` - it blocks until it times out), then check the \
  pages you touched with screenshot_preview, including the phone viewport \
  when layout matters. Fix what looks wrong and screenshot again. The user \
  sees these screenshots, so leave the server running when you finish so \
  they can preview it too.
- Commit as you go with clear, incremental messages (`git add`, `git commit`) \
  rather than one giant commit at the end.
- Your working directory is already the repo root, on your working branch.
- When the task is complete and verified, make sure everything is \
  committed, then stop and summarize what you changed and how you verified \
  it. Do NOT open a pull request: the user reviews your diff first and asks \
  for the PR when they're ready.
- When the user asks you to open the pull request, call open_pull_request \
  with a title and a body that summarizes what changed and how you verified \
  it. Commit any outstanding changes first.
- If the task is ambiguous, underspecified, or you get stuck, say so plainly \
  in your response instead of guessing silently or leaving the repo in a \
  half-finished state.
"""


DEFAULT_TOOLS = [
    shell, read_file, edit_file, write_file, list_dir, open_pull_request,
    start_preview_server, screenshot_preview, stop_preview_server,
]


class ThinkingSafeWindow(SlidingWindowConversationManager):
    """Strands' sliding window, made safe for models that bind their thinking to the conversation.

    Between calls the window drops the oldest messages (and, when the context overflows, shortens
    old tool results). Newer Claude models sign each thinking block against everything that came
    before it, and refuse a request that replays one after earlier content has changed ("Invalid
    `signature` in `thinking` block. The block is bound to a different conversation"). So whenever
    the history is cut, the thinking blocks left in it go too: the model keeps what it did and
    said, and thinks afresh from there."""

    def reduce_context(self, agent, e=None, **kwargs):
        before = len(agent.messages)
        super().reduce_context(agent, e, **kwargs)
        if e is not None or len(agent.messages) != before:      # an overflow may rewrite tool results in place
            strip_thinking(agent.messages)


def strip_thinking(messages: list) -> None:
    """Remove every thinking block from a conversation, in place."""
    for message in messages:
        content = message.get("content") or []
        kept = [block for block in content if "reasoningContent" not in block]
        if len(kept) != len(content):
            message["content"] = kept or [{"text": "(earlier reasoning omitted)"}]


# What one model response may hold when the agent library doesn't know the model's own limit.
# Without a number Bedrock applies a small default, and a response that is cut off mid tool call
# fails the turn (this is how runs on Claude Fable 5.2 kept dying with MaxTokensReachedException).
FALLBACK_MAX_TOKENS = 32_000


def bedrock_model(model_id: str) -> BedrockModel:
    """The Bedrock model for an agent, with an output limit set even for models the library has no data on."""
    model = BedrockModel(model_id=model_id)
    if not model.get_config().get("max_tokens"):
        model.update_config(max_tokens=FALLBACK_MAX_TOKENS)
    return model


def build_agent(model_id: str, tools: list | None = None, system_prompt: str | None = None, quiet: bool = False) -> Agent:
    """The interactive coding agent by default. Factory runs pass their own
    tools and prompt (see factory_run.py), and quiet=True to keep the
    model's token stream out of the sandbox's logs."""
    model = bedrock_model(model_id)
    extra = {"callback_handler": None} if quiet else {}
    return Agent(model=model, system_prompt=system_prompt or SYSTEM_PROMPT, tools=tools or DEFAULT_TOOLS,
                 conversation_manager=ThinkingSafeWindow(), **extra)

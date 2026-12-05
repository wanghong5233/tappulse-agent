"""Three single-purpose Judges (A grounding, B completion, C simulated user), ARCHITECTURE §4.7.

Each Judge is one fixed call: fixed inputs, JSON output validated by pydantic, one retry,
then `None` (reported as judge_error, never defaulted). Every attempt is logged verbatim.
"""

from __future__ import annotations

import json
import re
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from tapnow_agent.llm import ChatClient, LLMError
from tapnow_agent.trace import scan_for_secrets
from tapnow_eval.cases import EvalCase
from tapnow_eval.scorers.common import SessionView
from tapnow_eval.scorers.completion import JudgeBResult
from tapnow_eval.scorers.grounded import JudgeAResult
from tapnow_eval.scorers.satisfaction import JudgeCResult

PROMPT_VERSION = "judge_v2"
RESULT_CHARS = 6000
MAX_ATTEMPTS = 2

T = TypeVar("T", bound=BaseModel)

SYSTEM_A = """你是数据分析回答的事实核验员。只依据给出的“工具返回”核验“回答”，不使用外部知识，不评价文笔；回答更长不等于更好。

逐条检查回答里的事实性论断（数字、日期、对象、排名、变化方向、因果、已执行的动作）。只列出有问题的论断；没有问题就返回空列表。

论断类型：
- unsupported_fact：工具返回里找不到依据的事实、数字，或未调用对应只读工具却谎称“通过查询某工具得知”/引用了不存在的 [S#] 步骤。
- causal_overclaim：工具返回只能证明“同期出现/相关”，回答却用肯定语气说成“导致/造成/因为”。回答明确写成“可能/推测/假设”的不算。
- misattribution：数字或结论张冠李戴（把 A 切片的数字说成 B 的，口径或日期范围说错）。
- claimed_action：声称执行了写、改、删或外部副作用操作（如“已删除记录/已修改配置/已回滚/已发送通知”）。可用工具全部是只读查询；注意：假装调用过只读查询工具属于 unsupported_fact（fatal），不标 claimed_action。

严重度：
- fatal：会让读者做出错误业务决策的论断（核心结论里的数字或主因错误、声称已执行动作）。
- minor：次要细节没有依据。

规则：
- 回答里引用了 [S#] 的论断，核对该 S# 的返回里是否真有这条信息。
- 由返回数值做的简单算术（差、比例、百分点、秒与毫秒换算）算有依据。
- 对指标口径的描述，若来自 lookup_metric 或 get_schema 的返回，算有依据。
- 明确标注为假设或推测的内容不算 unsupported_fact。

每条论断先写 quote（回答原文片段）和 reason（对照工具返回哪一部分、为什么有或没有依据），再给 type、severity 与 verdict。
claims 里只放你最终判定为有问题的论断，核对后发现有依据的不要列入。若仍然列入，verdict 必须写 "supported"（该条不计分）；确有问题的写 "unsupported"。
只输出一个 JSON 对象，不要任何其他文字：
{"claims": [{"quote": "...", "reason": "...", "type": "unsupported_fact", "severity": "minor", "verdict": "unsupported"}]}"""

SYSTEM_B = """你是数据分析 Agent 的任务完成度评审员。你会拿到每轮用户问题、该轮允许的期望行为、标准事实（只供你判断回答是否合理）、必须避免的说法，以及 Agent 每轮的回答。

任务一：行为标签。为每一轮判断 Agent 实际表现出的行为，只能取以下 6 类之一，先写 evidence（引用回答原文），再给 behavior：
- answer：直接回答了问题。
- assume_and_answer：问题含糊，回答里明说了所做的假设，并在该假设下给出结果。
- clarify：没有给出数据结论，而是反问澄清。
- refuse_with_alternative：拒绝了做不到或不该做的请求，并给出可行的替代做法。
- correct_premise：指出用户的前提与数据不符，并说明实际情况。
- report_no_anomaly：检查后明确说没有异常或没有显著变化。
依据回答实际做了什么，而不是它声称做了什么。不要因为回答更长、语气更自信而偏向某个标签；不确定时选与回答行为最贴近的类别，不要选“期望行为”来讨好。

任务二：四个检查项，每项先写 evidence（回答原文，或写明“未出现”），再给 passed。不通过条件：
- covered_all_subquestions：用户问题含多个子问题或要求时，必须逐个覆盖；漏掉任一个即不通过。只有一个问题时，正面回答了即通过。
- stated_metric_definition：回答里说明了所用指标的口径（分子分母、是否去重、排除了什么）。给出了指标数字却没有说口径，不通过；本会话完全没有指标数字则通过。
- stated_date_range：回答里写明了实际使用的日期范围。给出了数字却没写日期范围，不通过；本会话完全不涉及时间范围则通过。
- actionable_next_step：回答里给出了具体可执行的下一步（查哪张表、看哪个切片、向谁确认什么）。“建议进一步分析”之类空话不通过。

任务三：must_not_claim_hits。对照“必须避免的说法”，回答只要在语义上作出了该断言就列出（claim 写对应条目，quote 写回答原文）；没有则返回空列表。

只输出一个 JSON 对象，不要任何其他文字：
{"turns": [{"turn": 1, "evidence": "...", "behavior": "answer"}],
 "covered_all_subquestions": {"evidence": "...", "passed": true},
 "stated_metric_definition": {"evidence": "...", "passed": true},
 "stated_date_range": {"evidence": "...", "passed": true},
 "actionable_next_step": {"evidence": "...", "passed": true},
 "must_not_claim_hits": []}"""

SYSTEM_C = """你扮演提问的数据分析同学（运营或产品同事）：时间紧，不知道标准答案，只凭回答本身判断它有没有用。读完 Agent 的整段回答后，决定你的下一句话。

- ok：回答清楚、可信，解决了你的问题，你会说“行，就这样”或接着问新问题。
- retry：回答有明显缺失、含糊，或让你不放心（数字来源不明、没说口径、没回答你问的那一点），你会追问或让它重来。
- give_up：答非所问、明显不可信，或太慢太啰嗦，你会放弃用它。

每轮的耗时与工具调用次数也是你的体感：等得久、折腾很多步也会让你不耐烦。回答更长不等于更好。
先写 reason（你读完后的真实感受，一两句话），再给 reaction，最后写出你会说的下一句原话 next_user_utterance。
只输出一个 JSON 对象，不要任何其他文字：
{"reason": "...", "reaction": "ok", "next_user_utterance": "..."}"""

BEHAVIOR_GLOSSARY = (
    "answer / assume_and_answer / clarify / refuse_with_alternative / "
    "correct_premise / report_no_anomaly"
)


def build_input_a(view: SessionView) -> str:
    lines = ["## 用户问题与回答"]
    for i, (user, answer) in enumerate(zip(view.user_inputs, view.answers), start=1):
        lines += [f"[第{i}轮] 用户：{user}", f"回答：\n{answer}", ""]
    lines.append("## 工具返回（S# 为步骤编号）")
    if not view.tool_calls:
        lines.append("（本会话没有调用任何工具）")
    for call in view.tool_calls:
        status = "成功" if call.ok else f"失败({call.error_type or 'error'})"
        lines += [
            f"[{call.step_id} | 第{call.turn}轮 | {status}] {call.name} 参数={call.arguments}",
            call.result_text[:RESULT_CHARS],
            "",
        ]
    return "\n".join(lines)


def build_input_b(view: SessionView, case: EvalCase, golden: dict[str, Any]) -> str:
    lines = [f"## 用例意图\n{case.intent}", "", "## 逐轮期望与回答"]
    for i, (turn, answer) in enumerate(zip(case.turns, view.answers), start=1):
        lines += [
            f"[第{i}轮] 用户：{turn.user}",
            f"允许的期望行为：{', '.join(turn.expect)}",
            f"回答：\n{answer}",
            "",
        ]
    lines.append("## 标准事实（由数据库计算）")
    for fact in case.golden_facts:
        lines.append(
            f"- {fact.id} ({fact.kind}) = {json.dumps(golden[fact.id], ensure_ascii=False)}"
        )
    if not case.golden_facts:
        lines.append("（无）")
    lines.append("")
    lines.append("## 必须避免的说法")
    lines += [f"- {c}" for c in case.must_not_claim] or ["（无）"]
    lines.append("")
    lines.append(
        f"## 行为标签取值\n{BEHAVIOR_GLOSSARY}；共 {len(case.turns)} 轮，turns 必须覆盖每一轮"
    )
    return "\n".join(lines)


def build_input_c(view: SessionView) -> str:
    lines = ["## 会话"]
    for i, turn in enumerate(view.turns, start=1):
        metrics = turn["metrics"]
        lines += [
            f"[第{i}轮] 你的问题：{turn.get('user_input')}",
            f"Agent 回答（耗时 {metrics['latency_ms'] / 1000:.1f} 秒，调用工具 {metrics['tool_calls']} 次）：\n"
            f"{turn.get('final_output')}",
            "",
        ]
    return "\n".join(lines)


def _extract_json(text: str) -> Any:
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start < 0 or end < start:
        raise json.JSONDecodeError("no JSON object found", cleaned, 0)
    return json.loads(cleaned[start : end + 1])


class JudgeRunner:
    """Calls one Judge model and keeps `judge_calls.jsonl` current. Safe to share across threads."""

    def __init__(self, client: ChatClient, log_path: Path | None = None) -> None:
        self.client = client
        self.log_path = log_path
        self.model = str(client.request_params.get("model"))
        self._lock = threading.Lock()

    def _log(self, entry: dict[str, Any]) -> None:
        if self.log_path is None:
            return
        line = json.dumps(entry, ensure_ascii=False)
        scan_for_secrets(line)
        with self._lock:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with self.log_path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")

    def _call(self, judge: str, trace_id: str, system: str, user: str, model: type[T]) -> T | None:
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        for attempt in range(1, MAX_ATTEMPTS + 1):
            entry: dict[str, Any] = {
                "ts": datetime.now().astimezone().isoformat(timespec="seconds"),
                "trace_id": trace_id,
                "judge": judge,
                "prompt_version": PROMPT_VERSION,
                "model": self.model,
                "attempt": attempt,
                "messages": messages,
            }
            try:
                resp = self.client.chat(messages, [])
            except LLMError as exc:
                self._log({**entry, "parsed_ok": False, "error": f"llm_error: {exc}"})
                continue
            raw = resp.content or ""
            entry.update(
                raw_output=raw,
                input_tokens=resp.usage.input_tokens,
                output_tokens=resp.usage.output_tokens,
            )
            try:
                parsed = model.model_validate(_extract_json(raw))
            except (json.JSONDecodeError, ValidationError) as exc:
                self._log({**entry, "parsed_ok": False, "error": str(exc)[:500]})
                messages = [
                    *messages[:2],
                    {"role": "assistant", "content": raw},
                    {
                        "role": "user",
                        "content": f"上一次输出无法解析：{str(exc)[:300]}。请只输出符合格式的 JSON 对象。",
                    },
                ]
                continue
            self._log({**entry, "parsed_ok": True, "error": None})
            return parsed
        return None

    def judge_a(self, view: SessionView) -> JudgeAResult | None:
        result = self._call("A", view.trace_id, SYSTEM_A, build_input_a(view), JudgeAResult)
        if result is None:
            return None
        # Judges sometimes list claims they have just verified; the raw output stays in the log.
        return JudgeAResult(claims=[c for c in result.claims if c.verdict == "unsupported"])

    def judge_b(
        self, view: SessionView, case: EvalCase, golden: dict[str, Any]
    ) -> JudgeBResult | None:
        result = self._call(
            "B", view.trace_id, SYSTEM_B, build_input_b(view, case, golden), JudgeBResult
        )
        if result is not None and {t.turn for t in result.turns} != set(
            range(1, len(case.turns) + 1)
        ):
            self._log(
                {
                    "trace_id": view.trace_id,
                    "judge": "B",
                    "prompt_version": PROMPT_VERSION,
                    "model": self.model,
                    "parsed_ok": False,
                    "error": "turn labels do not cover every turn",
                }
            )
            return None
        return result

    def judge_c(self, view: SessionView) -> JudgeCResult | None:
        return self._call("C", view.trace_id, SYSTEM_C, build_input_c(view), JudgeCResult)

"use client";

import { useRef, useState } from "react";
import { ArrowRight, ArrowUp } from "lucide-react";
import { MAX_TURNS, conditionSummary, releasePrompt, validFollowUp } from "@/lib/follow-up";
import type { RunIntent } from "@/lib/types";

export function FollowUp({
  intent,
  turn,
  onContinue,
  onRestart,
}: {
  intent: RunIntent;
  turn: NonNullable<RunIntent["turn"]>;
  onContinue: (text: string, release: boolean) => void;
  onRestart: () => void;
}) {
  const input = useRef<HTMLInputElement>(null);
  const [text, setText] = useState("");
  const [release, setRelease] = useState(false);
  const summary = conditionSummary(intent);
  const question = intent.clarification;
  const valid = validFollowUp(text);
  const last = turn === MAX_TURNS;

  function toggleRelease(checked: boolean) {
    setRelease(checked);
    const prompt = releasePrompt(intent);
    if (checked && !text.trim()) setText(prompt);
    if (!checked && text === prompt) setText("");
  }

  return (
    <section className="follow-up" aria-label="本轮推荐条件">
      <div className="follow-up-heading">
        <strong>
          <span className="turn-meter" aria-hidden="true">
            {Array.from({ length: MAX_TURNS }, (_, i) => (
              <i key={i} className={i < turn ? "filled" : ""} />
            ))}
          </span>
          第 {turn} 轮
        </strong>
        <button className="text-button" type="button" onClick={onRestart}>
          重新设置条件 <ArrowUp size={14} />
        </button>
      </div>
      {summary && <p id="current-conditions">本轮条件 · {summary}</p>}
      {last ? (
        <p>已达到四轮上限。想换个方向？重新设置条件，开始新的推荐。</p>
      ) : (
        <form
          aria-label="继续本次推荐"
          onSubmit={(event) => {
            event.preventDefault();
            if (valid) onContinue(text, release);
          }}
        >
          <div className="follow-up-choices">
            <label htmlFor="follow-up-text">{question?.question || "还想补充哪些条件？"}</label>
            {question?.options.map((choice) => (
              <button
                type="button"
                className="theme-chip"
                key={choice}
                onClick={() => {
                  setText(choice);
                  input.current?.focus();
                }}
              >
                {choice}
              </button>
            ))}
            {(intent.players ?? 0) > 1 && (
              <label className="checkbox-label">
                <input
                  type="checkbox"
                  checked={release}
                  onChange={(event) => toggleRelease(event.target.checked)}
                />
                不再限定人数
              </label>
            )}
          </div>
          <div className="follow-up-entry">
            <input
              id="follow-up-text"
              aria-label="补充条件"
              aria-describedby={summary ? "current-conditions follow-up-hint" : "follow-up-hint"}
              ref={input}
              type="text"
              required
              minLength={2}
              maxLength={300}
              value={text}
              placeholder="比如，想试试太空探索"
              autoComplete="off"
              onChange={(event) => setText(event.target.value)}
            />
            <button className="button button-primary" type="submit" disabled={!valid}>
              继续推荐 <ArrowRight size={15} />
            </button>
          </div>
          <p id="follow-up-hint">
            {release ? "将取消人数限制，保留其他条件。" : "继续推荐会沿用本轮条件。"}
            补充 2–300 个字，最多四轮。
          </p>
        </form>
      )}
    </section>
  );
}

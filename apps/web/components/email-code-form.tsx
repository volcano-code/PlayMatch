"use client";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, LoaderCircle, Mail } from "lucide-react";
import { api, ApiError } from "@/lib/api";
import type { User } from "@/lib/types";

export function EmailCodeForm({
  user,
  email,
  onEmailChange,
  onBack,
  onVerified,
  onReset,
}: {
  user?: User | null;
  email: string;
  onEmailChange: (value: string) => void;
  onBack: () => void;
  onVerified: () => void;
  onReset: () => void;
}) {
  const client = useQueryClient();
  const emailInput = useRef<HTMLInputElement>(null);
  const codeInput = useRef<HTMLInputElement>(null);
  const passwordInput = useRef<HTMLInputElement>(null);
  const repeatInput = useRef<HTMLInputElement>(null);
  const [pending, setPending] = useState<"send" | "confirm" | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [sent, setSent] = useState<{ email: string; until: number }>();
  const [now, setNow] = useState(Date.now);
  const active = useRef<AbortController | null>(null);
  const address = email.trim();
  const sameAddress = sent?.email === address.toLowerCase();
  const remaining = sameAddress ? Math.max(0, Math.ceil((sent.until - now) / 1000)) : 0;
  const endpoint = user ? "/auth/email-verification" : "/auth/password-reset";

  useEffect(() => () => active.current?.abort(), []);
  useEffect(() => {
    if (remaining <= 0) return;
    const timeout = window.setTimeout(() => setNow(Date.now()), 1000);
    return () => window.clearTimeout(timeout);
  }, [remaining]);

  async function perform(action: "send" | "confirm") {
    if (active.current || (!user && !emailInput.current?.reportValidity())) return;
    if (action === "send" && remaining) return;
    const code = codeInput.current!;
    const password = passwordInput.current?.value;
    if (action === "confirm" && !user && password !== repeatInput.current?.value) {
      setError("两次输入的密码不一致，请再确认一次。");
      repeatInput.current?.focus();
      return;
    }
    const controller = new AbortController();
    active.current = controller;
    const { signal } = controller;
    setPending(action);
    setError("");
    setNotice("");
    try {
      if (action === "send") {
        const result = await api<{ detail: string }>(`${endpoint}/request`, {
          method: "POST",
          signal,
          body: user ? undefined : JSON.stringify({ email: address }),
        });
        const time = Date.now();
        setSent({ email: address.toLowerCase(), until: time + 60_000 });
        setNow(time);
        setNotice(result.detail);
        code.value = "";
        code.focus();
      } else if (user) {
        const updated = await api<User>(`${endpoint}/confirm`, {
          method: "POST",
          signal,
          body: JSON.stringify({ code: code.value }),
        });
        await client.cancelQueries({ queryKey: ["me"] });
        if (signal.aborted) return;
        client.setQueryData(["me"], updated);
        onVerified();
      } else {
        await api<void>(`${endpoint}/confirm`, {
          method: "POST",
          signal,
          body: JSON.stringify({ email: address, code: code.value, new_password: password }),
        });
        onReset();
      }
    } catch (failure) {
      if (signal.aborted) return;
      if (user && failure instanceof ApiError && failure.status === 401) {
        client.invalidateQueries({ queryKey: ["me"] });
      }
      setError(failure instanceof ApiError ? failure.message : "连接失败，请检查网络后重试。");
    } finally {
      active.current = null;
      setPending(null);
    }
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    void perform("confirm");
  }

  return (
    <form className="stack-form" onSubmit={submit}>
      {user ? (
        <p className="account-address">
          <Mail size={19} />
          <bdi>{address}</bdi>
        </p>
      ) : (
        <label>
          注册邮箱
          <input
            ref={emailInput}
            autoFocus
            type="email"
            autoComplete="email"
            required
            maxLength={254}
            placeholder="you@example.com"
            value={email}
            readOnly={!!pending}
            onChange={(event) => {
              onEmailChange(event.target.value);
              if (codeInput.current) codeInput.current.value = "";
              setNotice("");
              setError("");
            }}
          />
        </label>
      )}
      <div>
        <label htmlFor="account-code">验证码</label>
        <div className="account-code-row">
          <input
            id="account-code"
            ref={codeInput}
            inputMode="numeric"
            pattern="[0-9]{8}"
            required
            maxLength={8}
            title="请输入 8 位数字验证码"
            aria-describedby="account-code-note"
            autoComplete="one-time-code"
            placeholder="8 位数字"
            readOnly={!!pending}
          />
          <button
            className="button button-secondary"
            type="button"
            disabled={!!pending || remaining > 0}
            onClick={() => perform("send")}
          >
            {pending === "send"
              ? "正在请求…"
              : remaining > 0
                ? `${remaining} 秒后重发`
                : sameAddress
                  ? "重新发送"
                  : "发送验证码"}
          </button>
        </div>
        <p
          className={notice ? "account-note mint" : "account-note muted"}
          id="account-code-note"
          role="status"
        >
          {notice || "验证码 10 分钟内有效，请勿转发给他人。"}
        </p>
      </div>
      {!user && (
        <>
          <label>
            新密码
            <input
              type="password"
              ref={passwordInput}
              autoComplete="new-password"
              required
              minLength={10}
              maxLength={128}
              readOnly={!!pending}
              placeholder="10 至 128 位字符"
            />
          </label>
          <label>
            确认新密码
            <input
              type="password"
              ref={repeatInput}
              autoComplete="new-password"
              required
              minLength={10}
              maxLength={128}
              readOnly={!!pending}
              placeholder="再次输入新密码"
            />
          </label>
          <p className="account-note muted">重置后，所有设备都需要重新登录。</p>
        </>
      )}
      {error && (
        <p className="error-message" role="alert">
          {error}
        </p>
      )}
      <button type="submit" disabled={!!pending} className="button button-primary full">
        {pending === "confirm" && <LoaderCircle className="spin" size={17} />}
        {user ? "确认验证" : "重置密码"}
      </button>
      {!user && (
        <button className="auth-link" type="button" onClick={onBack} disabled={!!pending}>
          <ArrowLeft size={14} />
          返回登录
        </button>
      )}
    </form>
  );
}

"use client";
import { useState, type FormEvent } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { ArrowRight, LoaderCircle, LockKeyhole, MailCheck } from "lucide-react";
import { api, ApiError } from "@/lib/api";
import type { Capabilities, User } from "@/lib/types";
import { EmailCodeForm } from "./email-code-form";
import { Modal } from "./modal";

const titles = {
  login: "继续你的冒险",
  register: "建立你的游戏清单",
  reset: "找回密码",
};

export function AuthDialog({
  open,
  user,
  mailStatus,
  onClose,
  onSuccess,
}: {
  open: boolean;
  user?: User | null;
  mailStatus?: Capabilities["account_email"];
  onClose: () => void;
  onSuccess: (text: string) => void;
}) {
  const [mode, setMode] = useState<keyof typeof titles>("login");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [resetDone, setResetDone] = useState(false);
  const client = useQueryClient();
  const mutation = useMutation({
    gcTime: 0,
    mutationFn: () =>
      api<User>(`/auth/${mode}`, {
        method: "POST",
        body: JSON.stringify({ email: email.trim(), password }),
      }),
    onSuccess: (account) => {
      client.setQueryData(["me"], account);
      client.invalidateQueries({ queryKey: ["watchlist"] });
      client.invalidateQueries({ queryKey: ["feedback"] });
      close();
      onSuccess("已登录，可以收藏游戏和保存喜好了。");
    },
  });
  function switchMode(next: keyof typeof titles) {
    setMode(next);
    setPassword("");
    setResetDone(false);
    mutation.reset();
  }
  function close() {
    switchMode("login");
    setEmail("");
    onClose();
  }
  function submit(event: FormEvent) {
    event.preventDefault();
    if (!mutation.isPending) mutation.mutate();
  }
  const available = mailStatus === "configured";
  const unavailable =
    mailStatus === "disabled"
      ? "当前站点未启用邮件服务，暂时无法验证邮箱或找回密码。"
      : "暂时无法确认邮件服务状态，请稍后刷新页面。";

  return (
    <Modal open={open} onClose={close} title={user ? "账户邮箱" : titles[mode]}>
      {user?.email_verified ? (
        <>
          <p className="account-address">
            <MailCheck className="mint" size={19} /> <bdi>{user.email}</bdi>
          </p>
          <p className="mint">邮箱已验证。</p>
        </>
      ) : user || mode === "reset" ? (
        available ? (
          <EmailCodeForm
            key={user?.id || "reset"}
            user={user}
            email={user?.email ?? email}
            onEmailChange={setEmail}
            onBack={() => switchMode("login")}
            onVerified={() => {
              close();
              onSuccess("邮箱已验证。");
            }}
            onReset={() => {
              switchMode("login");
              setResetDone(true);
            }}
          />
        ) : (
          <>
            {user && (
              <p className="account-address">
                <bdi>{user.email}</bdi>
              </p>
            )}
            <p className="muted">{unavailable}</p>
            {!user && (
              <button className="auth-link" onClick={() => switchMode("login")}>
                返回登录
              </button>
            )}
          </>
        )
      ) : (
        <>
          <p className="muted auth-intro">保存心动的游戏，让下一次推荐更了解你的喜好。</p>
          <div className="segmented" role="group" aria-label="账户操作">
            {(["login", "register"] as const).map((value) => (
              <button
                key={value}
                className={mode === value ? "selected" : ""}
                aria-pressed={mode === value}
                disabled={mutation.isPending}
                onClick={() => switchMode(value)}
              >
                {value === "login" ? "登录" : "注册"}
              </button>
            ))}
          </div>
          <form className="stack-form" onSubmit={submit}>
            {resetDone && (
              <p className="account-note mint" role="status">
                密码已重置，所有设备已退出。请用新密码登录。
              </p>
            )}
            <label>
              邮箱
              <input
                type="email"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                required
                autoComplete="email"
                placeholder="you@example.com"
                maxLength={254}
              />
            </label>
            <div className="auth-password">
              <label>
                密码
                <input
                  type="password"
                  autoFocus={resetDone}
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  required
                  minLength={10}
                  maxLength={128}
                  autoComplete={mode === "register" ? "new-password" : "current-password"}
                  placeholder="至少 10 位字符"
                />
              </label>
              {mode === "login" && available && (
                <button
                  type="button"
                  className="auth-link"
                  disabled={mutation.isPending}
                  onClick={() => switchMode("reset")}
                >
                  忘记密码？
                </button>
              )}
            </div>
            {!available && <p className="account-note muted">{unavailable}</p>}
            {available && mode === "register" && (
              <p className="account-note muted">注册后可在页顶的邮箱入口申请验证码。</p>
            )}
            {mutation.isError && (
              <p className="error-message" role="alert">
                {mutation.error instanceof ApiError
                  ? mutation.error.message
                  : "连接失败，请检查网络后重试。"}
              </p>
            )}
            <button
              className="button button-primary full"
              type="submit"
              disabled={mutation.isPending}
            >
              {mutation.isPending ? (
                <LoaderCircle className="spin" size={17} />
              ) : (
                <ArrowRight size={17} />
              )}
              {mutation.isPending ? "正在提交…" : mode === "login" ? "登录账户" : "创建账户"}
            </button>
          </form>
          <p className="fine-print">
            <LockKeyhole size={13} />
            密码仅通过账户接口提交，会话由安全 Cookie 管理。
          </p>
        </>
      )}
    </Modal>
  );
}

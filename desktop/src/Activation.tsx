import { useId, useState, type FormEvent } from "react";
import { KeyRound } from "lucide-react";
import { request } from "./bridge";
import { formatDateTime, uiText } from "./i18n";

export type LicenseStatus = {
  required: boolean;
  allowed: boolean;
  state: "disabled" | "unactivated" | "active" | "offline" | "offline_expired" | "expired" | "revoked" | "credential_error";
  expires_at?: number | null;
  offline_until?: number | null;
};

export default function Activation({
  status,
  onChange,
  paused,
}: {
  status: LicenseStatus;
  onChange: (status: LicenseStatus) => void;
  paused: boolean;
}) {
  const messages: Record<LicenseStatus["state"], string> = {
    disabled: "",
    unactivated: uiText("输入激活码后即可管理和下载素材，以及创建投稿任务。"),
    active: uiText("软件已激活。"),
    offline: uiText("正在使用已保存的授权，联网后会自动续验。"),
    offline_expired: uiText("离线授权已到期，请联网续验。"),
    expired: uiText("授权有效期已结束，请输入新的激活码。"),
    revoked: uiText("此授权已失效，请输入新的激活码。"),
    credential_error: uiText("无法访问系统凭据存储，请检查系统登录状态。"),
  };
  const inputId = useId();
  const [code, setCode] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const canActivate = ["unactivated", "expired", "revoked"].includes(status.state);

  const run = async (event: FormEvent) => {
    event.preventDefault();
    if (busy || paused || (canActivate && !code.trim())) return;
    setBusy(true);
    setError("");
    try {
      const updated = canActivate
        ? await request<LicenseStatus>("license.activate", { code: code.trim() })
        : await request<LicenseStatus>("license.renew");
      onChange(updated);
      if (updated.allowed) setCode("");
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : String(failure));
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="settings-card activation-card" aria-labelledby={inputId + "-title"}>
      <div className="section-title">
        <div className="service-icon" aria-hidden="true"><KeyRound size={20} /></div>
        <div>
          <h2 id={inputId + "-title"}>{uiText("软件激活")}</h2>
          <p role="status">{messages[status.state]}</p>
        </div>
      </div>
      <div className="section-body">
        {status.expires_at && (
          <p className="help">
            {uiText("授权有效期至 {p0}", { p0: formatDateTime(status.expires_at * 1000) })}
          </p>
        )}
        {status.state === "offline" && status.offline_until && (
          <p className="help">
            {uiText("离线可用至 {p0}", { p0: formatDateTime(status.offline_until * 1000) })}
          </p>
        )}
        {status.state !== "active" && (
          <form className="button-row" onSubmit={(event) => void run(event)}>
            {canActivate && (
              <label className="field" htmlFor={inputId}>
                {uiText("激活码")}
                <input
                  id={inputId}
                  autoComplete="off"
                  autoCapitalize="characters"
                  spellCheck={false}
                  maxLength={100}
                  value={code}
                  placeholder="SC-XXXX-XXXX-XXXX-XXXX-XXXX"
                  onChange={(event) => setCode(event.target.value)}
                  disabled={busy || paused}
                />
              </label>
            )}
            <button className="primary" disabled={busy || paused || (canActivate && !code.trim())}>
              {canActivate ? uiText("激活软件") : uiText("重新检查授权")}
            </button>
          </form>
        )}
        {error && <p className="error-text" role="alert">{uiText(error)}</p>}
      </div>
    </section>
  );
}

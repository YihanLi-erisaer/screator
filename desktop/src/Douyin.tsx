import { uiText, uiNode, confirmUi } from "./i18n";
import { useCallback, useEffect, useState } from "react";
import { operationId, request } from "./bridge";
import {
  labels,
  canConfirmPublication,
  canCancelUpload,
  progressPercent,
  progressSpeed,
  publicationUploading,
  type Task,
  type Publication,
  type Progress,
} from "./types";
import { AcfunChannelSelect, AcfunVerification } from "./Acfun";
import { YoutubePublicationFields } from "./Youtube";
import { XiaohongshuPublicationFields } from "./Xiaohongshu";
import { SocialPublicationFields, socialPlatforms } from "./Social";
import { StatusBadge } from "./StatusBadge";
import { ReportError } from "./Toast";

export function DouyinAccountPanel() {
  const [status, setStatus] = useState<any>(null);
  const [url, setUrl] = useState("");
  const [key, setKey] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const refresh = async (verify = false) =>
    setStatus(await request("douyin.auth.status", { verify }));
  useEffect(() => {
    void refresh().catch((e) => setError(String(e)));
  }, []);
  const run = async (work: () => Promise<unknown>) => {
    setBusy(true);
    setError("");
    try {
      await work();
      await refresh();
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  };
  const connectionLabel = !status
    ? error
      ? "检测失败"
      : "检测中"
    : status.can_sync
      ? "已连接"
      : status.account
        ? "需重新授权"
        : status.configured
          ? "未授权"
          : "未配置";
  return (
    <section className="settings-card section-body account-connection-panel">
      <div className="status-heading">
        <h3>{uiText("抖音同步投稿 · 单账号")}</h3>
        <StatusBadge
          tone={
            !status && !error
              ? "neutral"
              : status?.can_sync
                ? "success"
                : "error"
          }
        >
          {uiNode(connectionLabel)}
        </StatusBadge>
      </div>
      <p className="help">
        {uiText(
          "复用同一份视频、封面和翻译结果，抖音独立排队。需部署官方授权服务并取得发布权限。",
        )}
      </p>
      <ReportError message={error} />
      <p>
        {status?.account
          ? `${status.account.nickname} · ${uiText(status.account.auth_state === "valid" ? "已登录" : "需重新授权")}`
          : uiText("尚未绑定抖音账号")}
      </p>
      {!status?.account && (
        <>
          <label className="field">
            {uiText("HTTPS 授权服务地址")}
            <input
              value={url}
              type="url"
              placeholder="https://douyin.example.com"
              onChange={(e) => setUrl(e.target.value)}
            />
          </label>
          <label className="field">
            {uiText("服务配对密钥")}
            <input
              value={key}
              type="password"
              autoComplete="off"
              onChange={(e) => setKey(e.target.value)}
            />
          </label>
          <button
            disabled={busy || !url || !key}
            onClick={() =>
              void run(async () => {
                const result = await request("douyin.auth.configure", {
                  url,
                  pairing_key: key,
                });
                if (result.error) throw new Error(result.error);
                setKey("");
              })
            }
          >
            {uiText("保存服务连接")}
          </button>
        </>
      )}
      <div className="modal-actions">
        <button
          disabled={busy || !status?.configured}
          onClick={() => void run(() => request("douyin.auth.start"))}
        >
          {uiText("在浏览器授权抖音")}
        </button>
        <button
          disabled={busy || !status?.configured}
          onClick={() =>
            void run(async () => {
              const next = await request("douyin.auth.status", {
                verify: true,
              });
              if (next.error) throw new Error(next.error);
            })
          }
        >
          {uiText("检查授权状态")}
        </button>
        <button
          disabled={busy || !status?.configured}
          onClick={() => void run(() => request("douyin.auth.cancel"))}
        >
          {uiText("取消本次授权")}
        </button>
        {status?.account && (
          <>
            <button
              disabled={busy}
              onClick={() => {
                if (
                  confirmUi("请确认已排除抖音限流原因。恢复等待中的抖音队列？")
                )
                  void run(() => request("douyin.accounts.resume_uploads"));
              }}
            >
              {uiText("恢复抖音上传队列")}
            </button>
            <button
              disabled={busy}
              onClick={() => void run(() => request("douyin.auth.clear"))}
            >
              {uiText("退出登录")}
            </button>
            <button
              disabled={busy}
              onClick={() => {
                if (
                  confirmUi(
                    "归档抖音账号后才能绑定其他账号。未完成投稿必须先处理，历史记录保留。继续？",
                  )
                )
                  void run(() => request("douyin.accounts.archive"));
              }}
            >
              {uiText("归档并更换账号")}
            </button>
          </>
        )}
      </div>
      <p className="help">
        {uiText(
          "授权完成后点击“检查授权状态”。退出登录不会释放账号名额，也不会改变已有任务的目标账号。",
        )}
      </p>
    </section>
  );
}

function PublicationCard({
  pub,
  busy,
  run,
  onDirtyChange,
  progress,
}: {
  pub: Publication;
  busy: boolean;
  run: (work: () => Promise<unknown>) => Promise<void>;
  onDirtyChange: (id: string, dirty: boolean) => void;
  progress?: Progress;
}) {
  const [text, setText] = useState(pub.text);
  const acfun = (() => {
    try {
      return JSON.parse(pub.snapshot || "{}");
    } catch {
      return {};
    }
  })();
  const [title, setTitle] = useState(acfun.title || "");
  const [channelId, setChannelId] = useState(String(acfun.channel_id || ""));
  const [remote, setRemote] = useState("");
  useEffect(() => setText(pub.text), [pub.text, pub.publication_id]);
  useEffect(() => {
    setTitle(acfun.title || "");
    setChannelId(String(acfun.channel_id || ""));
  }, [pub.snapshot, pub.publication_id]);
  useEffect(() => {
    const changed =
      pub.platform === "douyin"
        ? text !== pub.text
        : pub.platform === "acfun" &&
          (title !== (acfun.title || "") ||
            channelId !== String(acfun.channel_id || ""));
    if (
      pub.platform !== "youtube" &&
      pub.platform !== "xiaohongshu" &&
      !socialPlatforms.some((platform) => platform === pub.platform)
    )
      onDirtyChange(pub.publication_id, changed);
  }, [
    text,
    title,
    channelId,
    pub.text,
    pub.snapshot,
    pub.platform,
    onDirtyChange,
  ]);
  const call = (method: string, extra = {}) =>
    run(() =>
      request(method, { publication_id: pub.publication_id, ...extra }),
    );
  return (
    <div className="section-body">
      <strong>
        {uiNode(
          {
            douyin: "抖音",
            acfun: "AcFun",
            bilibili: "Bilibili",
            youtube: "YouTube",
            twitter: "X（Twitter）",
            facebook: "Facebook Page",
            tiktok: "TikTok",
            xiaohongshu: "小红书",
          }[pub.platform],
        )}{" "}
        · {uiNode(labels[pub.status] || pub.status)}
      </strong>
      <p className="help">
        {uiText("目标账号：")}
        {pub.account_label || pub.account_id}{" "}
        {uiNode(
          pub.remote_id && uiText(" · 作品 ID：{p0}", { p0: pub.remote_id }),
        )}
      </p>
      <ReportError message={pub.error} />
      {pub.platform === "acfun" &&
        pub.status === "failed" &&
        /(?:40\d{4}|410\d{3}|安全验证)/.test(pub.error) && (
          <AcfunVerification
            publicationId={pub.publication_id}
            busy={busy}
            run={run}
          />
        )}
      {publicationUploading(pub.status) && (
        <p className="help">
          {uiNode(labels[progress?.stage || pub.status])}
          {` · ${progressPercent(progress) || uiText("进行中")}`}
          {progressSpeed(progress) && ` · ${progressSpeed(progress)}`}
        </p>
      )}
      {pub.platform === "douyin" && (
        <label className="field">
          {uiText("抖音文案（独立于 B 站简介）")}
          <textarea
            value={text}
            maxLength={1000}
            disabled={busy || pub.status !== "ready"}
            onChange={(e) => setText(e.target.value)}
          />
          {pub.status === "ready" && (
            <button
              disabled={busy || text === pub.text || !text.trim()}
              onClick={() =>
                void call("publications.update_metadata", {
                  text,
                  revision: pub.revision,
                })
              }
            >
              {uiText("保存抖音文案")}
            </button>
          )}
        </label>
      )}
      {pub.platform === "acfun" && (
        <div>
          <p className="help">
            {uiText(
              "AcFun 标题单独翻译，最多 50 字；简介和标签与本任务的 Bilibili 投稿一致。投稿类型为转载，来源链接使用原 YouTube URL。",
            )}
          </p>
          <label className="field">
            {uiText("AcFun 标题")}
            <input
              value={title}
              maxLength={50}
              disabled={busy || pub.status !== "ready"}
              onChange={(e) => setTitle(e.target.value)}
            />
          </label>
          {title !== (acfun.title || "") && (
            <p className="help">
              {uiText("当前输入 ")}
              {uiNode(title.length)}
              {uiText(" 字，已保存标题 ")}
              {String(acfun.title || "").length}
              {uiText(
                " 字。请先保存 AcFun 投稿信息，输入框中的修改才会用于投稿。",
              )}
            </p>
          )}
          <p className="help">
            {uiText("共用简介：")}
            {String(acfun.description || "").length}
            {uiText(" 字 · 共用标签：")}
            {(acfun.tags || []).join("、")}
          </p>
          <AcfunChannelSelect
            value={Number(channelId)}
            disabled={busy || pub.status !== "ready"}
            onChange={(value) => setChannelId(value ? String(value) : "")}
          />
          {!channelId && (
            <p className="help">
              {uiText("可以先保存标题草稿；确认投稿前仍需填写分区 ID。")}
            </p>
          )}
          {pub.status === "ready" && (
            <button
              disabled={
                busy ||
                !title.trim() ||
                !Number.isInteger(Number(channelId)) ||
                Number(channelId) < 0
              }
              onClick={() =>
                void call("publications.update_metadata", {
                  revision: pub.revision,
                  title,
                  channel_id: Number(channelId),
                })
              }
            >
              {uiText("保存 AcFun 投稿信息")}
            </button>
          )}
        </div>
      )}
      {pub.platform === "youtube" && (
        <YoutubePublicationFields
          pub={pub}
          busy={busy}
          run={run}
          onDirtyChange={onDirtyChange}
        />
      )}
      {pub.platform === "xiaohongshu" && (
        <XiaohongshuPublicationFields
          pub={pub}
          busy={busy}
          run={run}
          onDirtyChange={onDirtyChange}
        />
      )}
      {socialPlatforms.some((platform) => platform === pub.platform) && (
        <SocialPublicationFields
          pub={pub}
          busy={busy}
          run={run}
          onDirtyChange={onDirtyChange}
        />
      )}
      <div className="modal-actions">
        {["failed", "cancelled", "interrupted", "blocked_validation"].includes(
          pub.status,
        ) && (
          <button
            disabled={busy}
            onClick={() =>
              void call("publications.retry", { operation_id: operationId() })
            }
          >
            {uiText("继续此目标并预览")}
          </button>
        )}
        {(["queued", "waiting", "ready"].includes(pub.status) || canCancelUpload(pub)) && (
          <button
            disabled={busy}
            onClick={() => void call("publications.cancel")}
          >
            {uiText("取消此目标")}
          </button>
        )}
        {[
          "ready",
          "failed",
          "cancelled",
          "interrupted",
          "blocked_validation",
        ].includes(pub.status) && (
          <button
            disabled={busy}
            onClick={() => {
              if (
                confirmUi(
                  "明确放弃此投稿目标？其他目标完成后可能清理共享素材。",
                )
              )
                void call("publications.abandon");
            }}
          >
            {uiText("放弃此目标")}
          </button>
        )}
      </div>
      {pub.status === "submission_unknown" && (
        <>
          <p className="help">
            {uiText(
              "先核对对应账号的创作中心。上传完成不代表作品已创建；不明结果不会自动重发。",
            )}
          </p>
          <input
            aria-label={uiText("核对后的作品 ID")}
            value={remote}
            onChange={(e) => setRemote(e.target.value)}
            placeholder={uiText("核对后的作品 ID")}
          />
          <button
            disabled={busy || !remote.trim()}
            onClick={() => {
              if (confirmUi("确认此作品属于本次投稿？"))
                void call("publications.resolve", { remote_id: remote });
            }}
          >
            {uiText("登记已提交")}
          </button>
          <button
            disabled={busy}
            onClick={() => {
              if (confirmUi("确认平台上没有此作品？错误确认可能造成重复投稿。"))
                void call("publications.resolve", { not_submitted: true });
            }}
          >
            {uiText("确认未提交")}
          </button>
        </>
      )}
    </div>
  );
}

export function PublicationDetails({
  task,
  busy,
  action,
  refresh,
  dirty,
  onDirtyChange,
  progressMap,
}: {
  task: Task;
  busy: boolean;
  action: (work: () => Promise<unknown>) => Promise<void>;
  refresh: () => Promise<void>;
  dirty: boolean;
  onDirtyChange: (dirty: boolean) => void;
  progressMap: Record<string, Progress>;
}) {
  const [dirtyIds, setDirtyIds] = useState<string[]>([]);
  useEffect(
    () => onDirtyChange(dirtyIds.length > 0),
    [dirtyIds, onDirtyChange],
  );
  const markDirty = useCallback(
    (id: string, value: boolean) =>
      setDirtyIds((current) =>
        value
          ? current.includes(id)
            ? current
            : [...current, id]
          : current.includes(id)
            ? current.filter((x) => x !== id)
            : current,
      ),
    [],
  );
  const run = (work: () => Promise<unknown>) =>
    action(async () => {
      await work();
      await refresh();
    });
  return (
    <section>
      <h3>{uiText("各平台投稿结果")}</h3>
      {task.publications?.map((pub) => (
        <PublicationCard
          key={pub.publication_id}
          pub={pub}
          busy={busy}
          run={run}
          onDirtyChange={markDirty}
          progress={progressMap[pub.publication_id]?.run_id === task.run_id ? progressMap[pub.publication_id] : undefined}
        />
      ))}
      {task.status === "partial_success" &&
        task.publications?.some((p) => p.status === "ready") && (
          <button
            disabled={
              busy ||
              dirty ||
              task.publications.some(
                (pub) => pub.status === "ready" && !canConfirmPublication(pub),
              )
            }
            onClick={() => {
              if (
                confirmUi(
                  "仅提交尚未成功且已准备好的目标？已成功平台不会重复投稿。",
                )
              )
                void run(() =>
                  request("tasks.submit", {
                    task_id: task.task_id,
                    operation_id: operationId(),
                    targets: task.publications
                      ?.filter((p) => p.status === "ready")
                      .map((p) => p.publication_id),
                    revisions: Object.fromEntries(
                      task.publications!.map((p) => [
                        p.publication_id,
                        p.revision,
                      ]),
                    ),
                  }),
                );
            }}
          >
            {uiText("确认投稿未完成目标")}
          </button>
        )}
    </section>
  );
}

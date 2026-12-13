export interface Publication {
  account_label?: string;
  publication_id: string;
  platform: "bilibili" | "douyin" | "acfun" | "youtube" | "twitter" | "facebook" | "tiktok" | "xiaohongshu";
  account_id: string;
  status: string;
  revision: number;
  text: string;
  remote_id: string;
  error: string;
  snapshot?: string;
}

export const platformOptions: { value: Publication["platform"]; label: string }[] = [
  { value: "bilibili", label: "Bilibili" },
  { value: "acfun", label: "AcFun" },
  { value: "douyin", label: "抖音" },
  { value: "youtube", label: "YouTube" },
  { value: "twitter", label: "X（Twitter）" },
  { value: "facebook", label: "Facebook Page" },
  { value: "tiktok", label: "TikTok" },
  { value: "xiaohongshu", label: "小红书" },
];

export function canConfirmPublication(pub: Publication) {
  if (pub.platform === "xiaohongshu") {
    try {
      const value = JSON.parse(pub.snapshot || "{}");
      return typeof value.title === "string" && !!value.title.trim() && value.title.length <= 20 &&
        typeof value.description === "string" && !!value.description.trim() && value.description.length <= 1000;
    } catch { return false; }
  }
  if (pub.platform !== "tiktok") return true;
  try {
    const value = JSON.parse(pub.snapshot || "{}");
    return !!value.privacy_level && value.consent === true && value.original_content === true;
  } catch { return false; }
}
export interface Task {
  source_kind?: "youtube" | "local" | "material" | "image_post";
  source_image_paths?: string;
  image_paths?: string;
  local_path?: string;
  local_cover_path?: string;
  library_id?: string;
  asset_type?: string;
  imported_history?: boolean;
  publications?: Publication[];
  task_id: string;
  account_id: string | null;
  account_uid_snapshot: string | null;
  account_name_snapshot: string;
  revision: number;
  run_id?: string;
  wait_reason?: string;
  video_id: string;
  url: string;
  status: string;
  title_orig: string;
  title_zh: string;
  desc_orig: string;
  desc_zh: string;
  uploader: string;
  work_dir: string;
  video_path: string;
  cover_path: string;
  bv_id: string;
  error: string;
  created_at: string;
  updated_at: string;
  submitted_at?: string;
  snapshot?: { mode: string; settings: Record<string, unknown> };
  file_exists?: boolean;
  translation?: {
    state?: string;
    provider?: string;
    model_digest?: string;
    fallback_used?: boolean;
    fallback_reason?: string;
    elapsed_ms?: number;
    user_edited?: boolean;
    input_truncated?: boolean;
  };
}
export interface Config {
  work_dir: string;
  bili_tid: number;
  acfun_channel_id: number;
  youtube_category_id: string;
  youtube_privacy_status: "private" | "unlisted" | "public";
  youtube_made_for_kids: boolean;
  bili_tags: string;
  bili_line: string;
  youtube_max_height: number;
  youtube_audio_language: "auto" | "original" | "zh" | "en" | "ja" | "ko" | "es" | "fr" | "de" | "hi";
  upload_gap_seconds: number;
  theme: "system" | "dark" | "light";
  ui_language: "zh-CN" | "zh-HK" | "en";
  hwaccel: string;
  validation_cache: boolean;
  has_deepl_key: boolean;
  data_dir: string;
  youtube_cookies: boolean;
  instagram_cookies: boolean;
  vault_error: string;
  translation_primary: "local_llm" | "deepl";
  translation_fallback_enabled: boolean;
  translation_ready: boolean;
  readiness_pending?: boolean;
  translation_upgrade_notice?: boolean;
  local_llm_mode: "managed" | "external";
  local_llm_base_url: string;
  local_llm_model: string;
  local_llm_backend: "auto" | "vulkan" | "cpu";
  local_llm_backends?: string[];
  local_llm_timeout_seconds: number;
  translation_total_timeout_seconds: number;
}
export interface Progress {
  task_id?: string;
  publication_id?: string;
  platform?: "bilibili" | "douyin" | "acfun" | "youtube" | "twitter" | "facebook" | "tiktok" | "xiaohongshu";
  run_id?: string;
  stage: string;
  percent?: number | null;
  speed?: number | null;
  estimated?: boolean;
  speed_ratio?: number;
  eta?: number;
  remaining?: number;
  track?: string;
  backend?: string;
  provider?: string;
}
export interface ResourceSnapshot {
  scope: "application" | "worker";
  root_pid: number;
  sampled_at: number;
  interval_seconds: number | null;
  logical_cpu_count: number;
  system_memory_bytes: number;
  cpu_percent: number | null;
  memory_bytes: number | null;
  process_count: number;
  cpu_pending_processes: number;
  memory_unavailable_processes: number;
  inaccessible_processes: number;
  processes: {
    pid: number;
    parent_pid: number | null;
    name: string;
    cpu_percent: number | null;
    memory_bytes: number | null;
  }[];
}
export const labels: Record<string, string> = {
  downloaded: "下载完成",
  partial_success: "部分已提交",
  completed_with_abandon: "已结束（部分放弃）",
  pending_assets: "等待共享素材",
  blocked_validation: "平台校验未通过",
  queued: "等待投稿",
  waiting: "等待恢复",
  uploading_media: "上传素材",
  creating: "创建作品",
  abandoned: "已放弃",
  pending: "等待处理",
  fetching_meta: "读取信息",
  queued_download: "等待下载",
  downloading: "下载中",
  queued_validation: "等待校验",
  validating: "校验中",
  queued_upload: "等待准备 / 投稿",
  processing_cover: "处理封面",
  translating: "翻译中",
  ready: "待预览",
  uploading: "投稿中",
  submitted: "已提交",
  failed: "失败",
  cancelled: "已取消",
  cancel_requested: "正在取消",
  interrupted: "已中断",
  submission_unknown: "待核对",
  hashing: "读取文件指纹",
  upload_wait: "等待上传间隔",
  translation_wait: "等待翻译服务",
  translation_fallback: "切换翻译服务",
};
export const editable = (task: Task) => task.status === "ready";
export const retryable = (task: Task) =>
  ["failed", "cancelled", "interrupted"].includes(task.status);
export const active = (task: Task) =>
  ![
    "downloaded",
    "ready",
    "submitted",
    "failed",
    "cancelled",
    "interrupted",
    "submission_unknown",
    "partial_success",
    "completed_with_abandon",
  ].includes(task.status);
export function bytes(value: number) {
  return value >= 1024 ** 3
    ? `${(value / 1024 ** 3).toFixed(1)} GB`
    : `${(value / 1024 ** 2).toFixed(1)} MB`;
}
export function transferRate(value: number) {
  if (!Number.isFinite(value) || value < 0) return "";
  if (value >= 1024 ** 3) return `${(value / 1024 ** 3).toFixed(1)} GB/s`;
  if (value >= 1024 ** 2) return `${(value / 1024 ** 2).toFixed(1)} MB/s`;
  if (value >= 1024) return `${(value / 1024).toFixed(1)} KB/s`;
  return `${Math.round(value)} B/s`;
}
export const publicationUploading = (status: string) =>
  status === "uploading_media" || status === "creating";
export const canCancelUpload = (pub: Publication) =>
  pub.platform === "bilibili" && pub.status === "uploading_media";
export const progressPercent = (progress?: Progress) =>
  progress?.percent == null
    ? ""
    : `${progress.estimated ? "≈" : ""}${progress.percent.toFixed(1)}%`;
export function progressSpeed(progress?: Progress) {
  if (progress?.speed != null && progress.speed >= 1)
    return `${progress.estimated ? "≈" : ""}${transferRate(progress.speed)}`;
  if (progress?.speed_ratio != null) return `${progress.speed_ratio.toFixed(2)}×`;
  return "";
}
export interface BiliAccount {
  account_id: string;
  uid: string;
  nickname: string;
  remark: string;
  lifecycle: string;
  slot: number | null;
  auth_state: string;
}
export const accountLabel = (a: BiliAccount) =>
  `${a.remark || a.nickname || "Bilibili"} · UID ${a.uid}`;

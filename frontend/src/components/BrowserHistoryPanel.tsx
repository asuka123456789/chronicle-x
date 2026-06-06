import { FolderOpen, Loader2 } from "lucide-react";

import type { BrowserProfileCandidate } from "../types";
import { formatDate } from "../utils/formatters";

export type BrowserHistoryState = "idle" | "discovering" | "collecting" | "succeeded" | "failed";

type BrowserHistoryPanelProps = {
  profiles: BrowserProfileCandidate[];
  root: string;
  maxEventsPerProfile: number;
  state: BrowserHistoryState;
  message: string;
  nativePickerAvailable: boolean;
  onDiscoverProfiles: () => void;
  onChooseRoot: () => void;
  onRootChange: (root: string) => void;
  onMaxEventsPerProfileChange: (value: number) => void;
  onApproveProfile: (profile: BrowserProfileCandidate) => void;
  onCollect: () => void;
};

export function BrowserHistoryPanel({
  profiles,
  root,
  maxEventsPerProfile,
  state,
  message,
  nativePickerAvailable,
  onDiscoverProfiles,
  onChooseRoot,
  onRootChange,
  onMaxEventsPerProfileChange,
  onApproveProfile,
  onCollect,
}: BrowserHistoryPanelProps) {
  const busy = state === "discovering" || state === "collecting";
  return (
    <section className="rounded-3xl border border-white/10 bg-white/[0.04] p-6">
      <div className="flex flex-col gap-4 lg:flex-row lg:items-start lg:justify-between">
        <div>
          <p className="text-sm uppercase tracking-[0.24em] text-cyan-300">Browser history</p>
          <h2 className="mt-2 text-2xl font-semibold">Approve a profile before collection</h2>
          <p className="mt-2 max-w-3xl text-sm text-slate-400">
            Discovery previews profile paths and SQLite file metadata only. Chronicle X reads URL
            history only after you approve a root, and the backend still copies the database before
            opening it read-only.
          </p>
        </div>
        <button
          className="rounded-2xl border border-cyan-300/40 px-4 py-2 text-sm font-semibold text-cyan-100 transition hover:bg-cyan-300/10 disabled:cursor-not-allowed disabled:opacity-60"
          disabled={busy}
          onClick={onDiscoverProfiles}
        >
          {state === "discovering" ? (
            <span className="flex items-center gap-2">
              <Loader2 className="animate-spin" size={16} />
              Discovering
            </span>
          ) : (
            "Discover standard profiles"
          )}
        </button>
      </div>

      <div className="mt-5 grid gap-4 lg:grid-cols-[1fr_auto_10rem_auto]">
        <label className="flex flex-col gap-2">
          <span className="text-sm font-medium text-slate-300">Approved profile root</span>
          <input
            className="rounded-2xl border border-white/10 bg-slate-950 px-4 py-3 text-slate-100 outline-none ring-cyan-300/40 transition focus:ring-4"
            placeholder="C:\\Users\\you\\AppData\\Local\\Google\\Chrome\\User Data\\Default"
            value={root}
            onChange={(event) => onRootChange(event.target.value)}
          />
        </label>
        <button
          className="self-end rounded-2xl border border-cyan-300/40 px-4 py-3 font-semibold text-cyan-100 transition hover:bg-cyan-300/10 disabled:cursor-not-allowed disabled:opacity-60"
          disabled={busy || !nativePickerAvailable}
          title={nativePickerAvailable ? "Choose a browser profile folder" : "Available in Electron"}
          onClick={onChooseRoot}
        >
          <span className="flex items-center gap-2">
            <FolderOpen size={18} />
            Choose
          </span>
        </button>
        <label className="flex flex-col gap-2">
          <span className="text-sm font-medium text-slate-300">Max events/profile</span>
          <input
            className="rounded-2xl border border-white/10 bg-slate-950 px-4 py-3 text-slate-100 outline-none ring-cyan-300/40 transition focus:ring-4"
            min={1}
            max={5000}
            type="number"
            value={maxEventsPerProfile}
            onChange={(event) => onMaxEventsPerProfileChange(Number(event.target.value))}
          />
        </label>
        <button
          className="self-end rounded-2xl bg-cyan-300 px-6 py-3 font-semibold text-slate-950 transition hover:bg-cyan-200 disabled:cursor-not-allowed disabled:opacity-60"
          disabled={busy || !root.trim()}
          onClick={onCollect}
        >
          {state === "collecting" ? (
            <span className="flex items-center gap-2">
              <Loader2 className="animate-spin" size={18} />
              Collecting
            </span>
          ) : (
            "Collect approved history"
          )}
        </button>
      </div>

      <p className="mt-4 rounded-2xl bg-slate-950/60 p-3 text-sm text-slate-300">{message}</p>

      {profiles.length > 0 ? (
        <div className="mt-5 grid gap-3 md:grid-cols-2 xl:grid-cols-3">
          {profiles.map((profile) => (
            <article
              className="rounded-2xl border border-white/10 bg-slate-950/70 p-4 text-sm"
              key={`${profile.history_kind}:${profile.history_path}`}
            >
              <div className="flex flex-wrap items-center justify-between gap-3">
                <span className="rounded-full bg-white/10 px-3 py-1 text-xs text-cyan-100">
                  {profile.browser}
                </span>
                <span className="text-xs text-slate-500">{profile.history_kind}</span>
              </div>
              <h3 className="mt-3 font-semibold text-slate-100">{profile.profile_name}</h3>
              <ProfileDatum label="Profile root" value={profile.profile_path} />
              <ProfileDatum label="History database" value={profile.history_path} />
              <div className="mt-3 grid gap-2 text-xs text-slate-400">
                <span>Size: {formatBytes(profile.history_size_bytes)}</span>
                <span>
                  Modified:{" "}
                  {profile.history_modified_at ? formatDate(profile.history_modified_at) : "unknown"}
                </span>
              </div>
              <button
                className="mt-4 w-full rounded-2xl border border-cyan-300/40 px-4 py-2 font-semibold text-cyan-100 transition hover:bg-cyan-300/10 disabled:cursor-not-allowed disabled:opacity-60"
                disabled={busy}
                onClick={() => onApproveProfile(profile)}
              >
                Approve this profile root
              </button>
            </article>
          ))}
        </div>
      ) : null}
    </section>
  );
}

function ProfileDatum({ label, value }: { label: string; value: string }) {
  return (
    <div className="mt-3">
      <div className="text-xs uppercase tracking-[0.16em] text-slate-500">{label}</div>
      <div className="mt-1 break-words text-xs text-slate-300">{value}</div>
    </div>
  );
}

function formatBytes(value: number | null) {
  if (value === null) {
    return "unknown";
  }
  if (value < 1024) {
    return `${value} B`;
  }
  const units = ["KiB", "MiB", "GiB"];
  let size = value / 1024;
  let unitIndex = 0;
  while (size >= 1024 && unitIndex < units.length - 1) {
    size /= 1024;
    unitIndex += 1;
  }
  return `${size.toFixed(size >= 10 ? 0 : 1)} ${units[unitIndex]}`;
}

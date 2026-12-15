"use client";

import React, { useState } from "react";
import { ChevronDown, ChevronUp, Layers, Unlink } from "lucide-react";
import { useI18n } from "@/lib/i18n";
import type { EntityEvidenceGroup, ExcludeEntityPayload } from "@/lib/types";

interface EntityEvidenceStripProps {
  groups: EntityEvidenceGroup[];
  disabled?: boolean;
  onExcludeSource: (payload: ExcludeEntityPayload) => void;
  onSuggestMissing: (clusterLabel: string) => void;
}

export function EntityEvidenceStrip({
  groups,
  disabled = false,
  onExcludeSource,
  onSuggestMissing,
}: EntityEvidenceStripProps) {
  const { pick } = useI18n();
  const [expanded, setExpanded] = useState(false);

  if (!groups || groups.length === 0) return null;

  const totalSources = groups.reduce((acc, g) => acc + (g.sources?.length || 0), 0);
  const totalTxCount = groups.reduce((acc, g) => acc + (g.total_count || 0), 0);
  if (totalSources === 0) return null;

  const primaryLabel = groups[0]?.canonical_brand || groups[0]?.cluster_label || "";

  return (
    <div data-testid="entity-evidence-strip" className="space-y-2">
      <button
        type="button"
        onClick={() => setExpanded((prev) => !prev)}
        data-testid="entity-evidence-toggle"
        className="inline-flex min-h-[38px] max-w-full items-center gap-1.5 rounded-full border border-[var(--border-hairline)] bg-[var(--bg-elevated)] px-3 py-1 text-xs font-medium text-[var(--fg-secondary)] transition-colors hover:border-[var(--border-strong)] hover:text-[var(--fg-primary)]"
      >
        <Layers className="h-3.5 w-3.5 shrink-0 text-[var(--fg-muted)]" />
        <span className="truncate">
          {pick(
            `Đã gộp ${totalSources} tên sao kê · ${totalTxCount} giao dịch`,
            `Combined ${totalSources} statement name${totalSources === 1 ? "" : "s"} · ${totalTxCount} tx`
          )}
        </span>
        {expanded ? (
          <ChevronUp className="h-3.5 w-3.5 shrink-0 text-[var(--fg-muted)]" />
        ) : (
          <ChevronDown className="h-3.5 w-3.5 shrink-0 text-[var(--fg-muted)]" />
        )}
      </button>

      {expanded && (
        <div
          data-testid="entity-evidence-panel"
          className="rounded-[12px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-3 space-y-3"
        >
          {groups.map((group, gIdx) => {
            const targetBrand = group.canonical_brand || group.cluster_label;
            return (
              <div key={`${group.cluster_label}-${gIdx}`} className="space-y-2">
                {groups.length > 1 && (
                  <div className="flex items-center justify-between gap-2 border-b border-[var(--border-hairline)] pb-1.5 text-xs">
                    <span className="font-semibold text-[var(--fg-primary)]">
                      {group.cluster_label}
                    </span>
                    <span className="font-mono text-[11px] tabular-nums text-[var(--fg-secondary)]">
                      {group.total_amount_formatted} ·{" "}
                      {pick(`${group.total_count} GD`, `${group.total_count} tx`)}
                    </span>
                  </div>
                )}

                <ul className="space-y-1.5">
                  {group.sources.map((src) => (
                    <li
                      key={`${group.cluster_label}-${src.merchant_raw}`}
                      data-testid="entity-evidence-row"
                      className="flex flex-wrap items-center justify-between gap-2 rounded-[10px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-2.5 py-2 text-xs"
                    >
                      <div className="min-w-0 flex-1">
                        <p className="truncate font-medium text-[var(--fg-primary)]">
                          {src.merchant_raw}
                        </p>
                        <p className="font-mono text-[11px] tabular-nums text-[var(--fg-muted)]">
                          {pick(`${src.tx_count} giao dịch`, `${src.tx_count} tx`)} ·{" "}
                          <span className="text-[var(--fg-secondary)]">
                            {src.subtotal_formatted}
                          </span>
                        </p>
                      </div>

                      {targetBrand && (
                        <button
                          type="button"
                          disabled={disabled}
                          data-testid="entity-evidence-exclude-btn"
                          onClick={() =>
                            onExcludeSource({
                              merchant_raw: src.merchant_raw,
                              exclude_from_brand: targetBrand,
                            })
                          }
                          className="inline-flex min-h-[34px] shrink-0 items-center gap-1 rounded-full border border-[var(--border-hairline)] bg-[var(--bg-elevated)] px-2.5 py-1 text-[11px] font-medium text-[var(--fg-secondary)] transition-colors hover:border-[var(--accent-warn)]/50 hover:text-[var(--accent-warn)] disabled:opacity-50"
                        >
                          <Unlink className="h-3 w-3" />
                          {pick("Không thuộc nhóm này", "Exclude")}
                        </button>
                      )}
                    </li>
                  ))}
                </ul>
              </div>
            );
          })}

          {primaryLabel && (
            <div className="flex justify-end pt-0.5">
              <button
                type="button"
                disabled={disabled}
                onClick={() => onSuggestMissing(primaryLabel)}
                className="text-[11px] font-medium text-[var(--fg-muted)] underline-offset-2 hover:text-[var(--fg-primary)] hover:underline disabled:opacity-50"
              >
                {pick("Thiếu tên sao kê khác?", "Missing another statement name?")}
              </button>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

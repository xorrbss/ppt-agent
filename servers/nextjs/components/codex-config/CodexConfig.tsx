"use client";
import Image from "next/image";
import { useTranslations } from "next-intl";
import { ArrowRight, Loader2, RefreshCw, Trash2 } from "lucide-react";
import CodexModelSelect from "./CodexModelSelect";
import { useCodexAuth } from "./useCodexAuth";

export type CodexConfigVariant = "onboarding" | "settings";

export interface CodexConfigProps {
  codexModel: string;
  codexReasoningEffort: string;
  onInputChange: (value: string | boolean, field: string) => void;
  /**
   * "onboarding" is the wide first-run card: it adopts ChatGPT as the active
   * provider once a session exists and leaves model selection to the page.
   * "settings" is the narrow provider column and owns the model dropdown.
   */
  variant?: CodexConfigVariant;
}

export default function CodexConfig({
  codexModel,
  codexReasoningEffort,
  onInputChange,
  variant = "onboarding",
}: CodexConfigProps) {
  const t = useTranslations("a2cCodexConfig");
  const dense = variant === "settings";
  const {
    authStatus,
    accountId,
    username,
    email,
    manualCode,
    setManualCode,
    isExchanging,
    isLoggingOut,
    isRefreshing,
    handleSignIn,
    handleManualExchange,
    handleCancelPolling,
    handleSignOut,
    handleRefreshToken,
  } = useCodexAuth({
    codexModel,
    onInputChange,
    adoptProviderOnSignedIn: !dense,
  });

  const rootClass = dense ? "space-y-4" : "mb-5 space-y-4 font-syne";
  const badgeClass = `flex shrink-0 items-center justify-center rounded-full ${dense ? "h-8 w-8" : "h-10 w-10"
    }`;
  const titleClass = `font-medium text-[#191919] ${dense ? "text-sm" : "text-lg"}`;
  const iconButtonClass = `flex items-center justify-center rounded-full border border-surface transition-colors disabled:opacity-40 ${dense ? "h-8 w-8 bg-surface hover:bg-[#E4E5E6]" : "px-3.5 py-2.5"
    }`;

  const openAiBadge = (
    <div className={`${badgeClass} bg-[#333333]`}>
      <Image
        src="/providers/OpenAI-white.png"
        alt={t("openAiLogo")}
        width={27}
        height={27}
        className={dense ? "h-[18px] w-[18px]" : "h-[27px] w-[27px]"}
      />
    </div>
  );

  const spinnerBadge = (
    <div className={`${badgeClass} bg-surface`}>
      <Loader2
        className={`animate-spin text-[#191919] ${dense ? "h-4 w-4" : "h-5 w-5"}`}
      />
    </div>
  );

  if (authStatus === "checking") {
    return (
      <div
        className={`flex items-center gap-3 rounded-[8px] border border-surface p-3 ${dense ? "" : "mb-5 font-syne"
          }`}
      >
        {spinnerBadge}
        <div className="min-w-0 text-start">
          <h4 className={titleClass}>{t("checking")}</h4>
          {!dense && (
            <p className="text-sm font-normal text-[#B3B3B3]">
              {t("checkingConnection")}
            </p>
          )}
        </div>
      </div>
    );
  }

  if (authStatus === "polling") {
    return (
      <div className={rootClass}>
        <div className="flex items-center justify-between gap-4 rounded-[8px] border border-surface p-3">
          <div className="flex min-w-0 flex-1 items-center gap-3">
            {spinnerBadge}
            <div className="min-w-0 text-start">
              <h4 className={titleClass}>{t("waitingForSignIn")}</h4>
              {!dense && (
                <p className="text-sm font-normal text-[#B3B3B3]">
                  {t("finishInBrowser")}
                </p>
              )}
            </div>
          </div>
          <button
            type="button"
            onClick={handleCancelPolling}
            className="shrink-0 text-xs text-[#B3B3B3] underline underline-offset-2 transition-colors hover:text-[#191919]"
          >
            {t("cancel")}
          </button>
        </div>

        <div className="space-y-2 rounded-[8px] border border-surface p-3">
          <p className="text-xs font-normal text-[#666666]">
            {t("pasteRedirectHint")}
          </p>
          <div className="flex gap-2">
            <input
              type="text"
              placeholder={t("pasteRedirectPlaceholder")}
              className="min-w-0 flex-1 rounded-[8px] border border-surface px-3 py-2.5 text-sm text-[#191919] outline-none transition-colors placeholder:text-[#666666] focus:border-[#555555]"
              value={manualCode}
              onChange={(event) => setManualCode(event.target.value)}
            />
            <button
              type="button"
              onClick={handleManualExchange}
              disabled={isExchanging || !manualCode.trim()}
              className="flex shrink-0 items-center justify-center rounded-[8px] bg-surface px-4 py-2.5 text-sm font-medium text-[#191919] transition-colors hover:bg-[#E4E5E6] disabled:opacity-40 disabled:hover:bg-surface"
            >
              {isExchanging ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : (
                t("submit")
              )}
            </button>
          </div>
        </div>
      </div>
    );
  }

  if (authStatus === "authenticated") {
    return (
      <div className={rootClass}>
        <div
          className={`flex items-center justify-between gap-3 rounded-[8px] border border-surface ${dense ? "p-3" : "p-5"
            }`}
        >
          <div className="flex min-w-0 flex-1 items-center gap-3">
            {openAiBadge}
            <div className="min-w-0 flex-1">
              <p className="truncate text-sm font-medium text-[#191919]">
                {username ||
                  email ||
                  (accountId ? t("account", { id: accountId }) : t("chatGptAccount"))}
              </p>
              {email && username && (
                <p className="truncate text-xs text-[#B3B3B3]">{email}</p>
              )}
              {!email && accountId && (
                <p className="truncate text-xs text-[#B3B3B3]">{t("idLabel")} {accountId}</p>
              )}
              <p className="text-xs text-[#B3B3B3]">{t("signedIn")}</p>
            </div>
          </div>
          <div className="flex shrink-0 gap-1.5">
            {dense && (
              <button
                type="button"
                onClick={handleSignIn}
                disabled={isRefreshing || isLoggingOut}
                className="rounded-full border border-surface px-3 text-xs font-medium hover:bg-surface disabled:opacity-40"
              >
                {t("switchAccount")}
              </button>
            )}
            <button
              type="button"
              onClick={handleRefreshToken}
              disabled={isRefreshing || isLoggingOut}
              title={t("refreshToken")}
              className={iconButtonClass}
            >
              {isRefreshing ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin text-[#191919]" />
              ) : (
                <RefreshCw className="h-3.5 w-3.5 text-[#191919]" />
              )}
            </button>
            <button
              type="button"
              onClick={handleSignOut}
              disabled={isLoggingOut || isRefreshing}
              title={t("signOut")}
              className={iconButtonClass}
            >
              {isLoggingOut ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin text-[#191919]" />
              ) : (
                <Trash2 className="h-3.5 w-3.5 text-[#191919]" />
              )}
            </button>
          </div>
        </div>

        {dense && (
          <CodexModelSelect
            codexModel={codexModel}
            codexReasoningEffort={codexReasoningEffort}
            onSelect={(modelId, effort) => {
              onInputChange(modelId, "codex_model");
              onInputChange(effort, "codex_reasoning_effort");
            }}
          />
        )}
      </div>
    );
  }

  if (dense) {
    return (
      <button
        type="button"
        onClick={handleSignIn}
        className="w-fit rounded-[48px] bg-surface px-3.5 py-2.5 text-xs font-semibold text-[#101323] transition-colors hover:bg-[#E4E5E6]"
      >
        {t("signIn")}
      </button>
    );
  }

  return (
    <button
      type="button"
      onClick={handleSignIn}
      className="mb-5 flex w-full items-center justify-between rounded-[12px] border border-surface p-5 font-syne transition-colors duration-300 hover:bg-[#F7F6F9]"
    >
      <div className="flex flex-1 items-center gap-2">
        {openAiBadge}
        <div className="flex-1 text-start">
          <h4 className="text-sm font-medium text-[#191919]">{t("signIn")}</h4>
          <p className="text-xs font-normal text-[#B3B3B3]">
            {t("noApiKey")}
          </p>
        </div>
      </div>
      <ArrowRight className="h-[22px] w-[22px] text-[#4C4C4C]" />
    </button>
  );
}

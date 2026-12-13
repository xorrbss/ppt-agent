import { Textarea } from "@/components/ui/textarea";
import { useTranslations } from "next-intl";
import React, { useEffect, useId, useRef } from "react";

interface PromptInputProps {
  value: string;
  onChange: (value: string) => void;
  onSubmit?: () => void;
  submitEnabled?: boolean;
  label?: string;
  placeholder?: string;
}

export function PromptInput({ value, onChange, onSubmit, submitEnabled = true, label, placeholder }: PromptInputProps) {
  const t = useTranslations("upload");
  const id = useId();
  const textareaRef = useRef<HTMLTextAreaElement>(null);

  useEffect(() => {
    const textarea = textareaRef.current;
    if (!textarea) return;

    textarea.style.height = "auto";
    textarea.style.height = `${Math.min(Math.max(textarea.scrollHeight, 76), 184)}px`;
  }, [value]);

  const handleKeyDown = (event: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (
      event.key === "Enter" &&
      (event.ctrlKey || event.metaKey) &&
      !event.shiftKey &&
      !event.altKey &&
      !event.nativeEvent.isComposing &&
      event.nativeEvent.keyCode !== 229 &&
      onSubmit
    ) {
      event.preventDefault();
      if (submitEnabled && !event.repeat) onSubmit();
    }
  };

  return (
    <div className="rounded-xl focus-within:ring-2 focus-within:ring-violet-400 focus-within:ring-offset-2">
      <label htmlFor={id} className={label ? "mb-2 block px-2 pt-1 text-sm font-semibold text-slate-700" : "sr-only"}>
        {label ?? t("promptLabel")}
      </label>
      <Textarea
      id={id}
      ref={textareaRef}
      value={value}
      rows={2}
      aria-keyshortcuts={onSubmit ? "Control+Enter Meta+Enter" : undefined}
      onChange={(event) => onChange(event.target.value)}
      onKeyDown={handleKeyDown}
      placeholder={placeholder ?? t("promptPlaceholder")}
      data-testid="prompt-input"
      className="custom_scrollbar min-h-[76px] max-h-[184px] resize-none overflow-y-auto border-0 bg-transparent px-2 py-1 text-base font-normal leading-7 text-slate-900 shadow-none placeholder:font-normal placeholder:text-slate-500 focus-visible:ring-0 focus-visible:ring-offset-0 md:text-[17px]"
      />
    </div>
  );
}

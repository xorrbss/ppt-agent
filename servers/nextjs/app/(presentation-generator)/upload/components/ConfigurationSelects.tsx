import CommonHeaderDesignInput from "./CommonHeaderDesignInput";
import { hasCommonHeader } from "@/lib/common-header-design";
import { PresentationConfig } from "../type";
import { useEffect, useState } from "react";
import { Check, ChevronUp } from "lucide-react";
import {
    Command,
    CommandGroup,
    CommandItem,
    CommandList,
} from "@/components/ui/command";
import {
    Popover,
    PopoverContent,
    PopoverTrigger,
} from "@/components/ui/popover";
import { cn } from "@/lib/utils";
import { Input } from "@/components/ui/input";
import {
    clampSlideCountValue,
    MAX_NUMBER_OF_SLIDES,
} from "@/utils/presentationLimits";
import AdvanceSettings from "./AdvanceSettings";
import { CanvasSelect } from "./CanvasSelect";
import type { DocumentCanvas } from "@/lib/document-canvas";
import { useTranslations } from "next-intl";
import { useUploadComposerCopy } from "./upload-page/useUploadComposerCopy";

// Types
interface ConfigurationSelectsProps {
    config: PresentationConfig;
    onConfigChange: (key: keyof PresentationConfig, value: any) => void;
    sourceContentMode?: boolean;
    authoredStyle: string;
    hasCompanyStandard?: boolean;
    sourceDocumentCanvas?: DocumentCanvas | null;
  children?: React.ReactNode;
}

// Constants
const SLIDE_OPTIONS = [
    "5",
    ...Array.from({ length: 13 }, (_, index) => String(index + 8)),
    ...Array.from(
        { length: Math.floor((MAX_NUMBER_OF_SLIDES - 25) / 5) + 1 },
        (_, index) => String(25 + index * 5),
    ),
];

/**
 * Renders a select component for slide count
 */
const SlideCountSelect: React.FC<{
    value: string | null;
    onValueChange: (value: string) => void;
    open: boolean;
    onOpenChange: (open: boolean) => void;
}> = ({ value, onValueChange, open, onOpenChange }) => {
    const [customInput, setCustomInput] = useState(
        value && !SLIDE_OPTIONS.includes(value) ? value : ""
    );

    useEffect(() => {
        if (value && !SLIDE_OPTIONS.includes(value)) {
            setCustomInput(value);
        } else {
            setCustomInput("");
        }
    }, [value]);

    const applyCustomValue = () => {
        const sanitized = clampSlideCountValue(customInput);
        if (sanitized && Number(sanitized) > 0) {
            onValueChange(sanitized);
            onOpenChange(false);
        }
    };

  const copy = useUploadComposerCopy();
  const displayLabel = value ? copy.slideCount(value) : copy.automatic;

    return (
        <Popover open={open} onOpenChange={onOpenChange}>
            <PopoverTrigger asChild>
                <button
                    role="combobox"
                    name="slides"
                    data-testid="slides-select"
                    aria-controls="slide-count-options"
                    aria-expanded={open}
                    className="shrink-0 min-w-[140px] max-w-full whitespace-nowrap font-syne font-medium text-slate-600 focus-visible:ring-violet-300 flex justify-between items-center gap-2 h-9 rounded-xl bg-slate-50 px-3 ring-1 ring-inset ring-slate-200/80 shadow-none hover:bg-slate-100"
                >
                    <svg xmlns="http://www.w3.org/2000/svg" width="14" height="14" viewBox="0 0 14 14" fill="none">
                        <path d="M4.0835 12.25H9.91683" stroke="black" strokeLinecap="round" strokeLinejoin="round" />
                        <path d="M11.6665 1.75H2.33317C1.68884 1.75 1.1665 2.27233 1.1665 2.91667V8.75C1.1665 9.39433 1.68884 9.91667 2.33317 9.91667H11.6665C12.3108 9.91667 12.8332 9.39433 12.8332 8.75V2.91667C12.8332 2.27233 12.3108 1.75 11.6665 1.75Z" stroke="black" strokeLinecap="round" strokeLinejoin="round" />
                    </svg>
                    <span className="flex flex-1 items-center gap-2.5">
                        <span className="text-xs font-medium whitespace-nowrap">{displayLabel}</span>
                    </span>
                    <ChevronUp className="ml-2 h-4 w-4 shrink-0" />
                </button>
            </PopoverTrigger>
            <PopoverContent id="slide-count-options" className="w-[140px] p-0 font-syne" align="end">
                <div
                    className="sticky top-0 z-10 bg-white p-2 border-b"
                    onMouseDown={(e) => e.stopPropagation()}
                    onPointerDown={(e) => e.stopPropagation()}
                    onClick={(e) => e.stopPropagation()}
                >
                    <div className="flex items-center gap-2">
                        <Input
                            inputMode="numeric"
                            pattern="[0-9]*"
                            value={customInput}
                            onMouseDown={(e) => e.stopPropagation()}
                            onPointerDown={(e) => e.stopPropagation()}
                            onClick={(e) => e.stopPropagation()}
                            onChange={(e) => {
                                const next = clampSlideCountValue(e.target.value);
                                setCustomInput(next);
                                if (next && Number(next) > 0) {
                                    onValueChange(next);
                                }
                            }}
                            onKeyDown={(e) => {
                                if (e.key === "Enter") {
                                    e.preventDefault();
                                    applyCustomValue();
                                }
                            }}
                            onBlur={applyCustomValue}
                            placeholder="--"
              aria-label={copy.maxSlides(MAX_NUMBER_OF_SLIDES)}
                            className="h-8 w-16 px-2 text-sm"
                        />
            <span className="text-sm font-medium">{copy.slides}</span>
                    </div>
                </div>
                <Command>
                    <CommandList>
                        <CommandGroup>
                            {SLIDE_OPTIONS.map((option) => (
                                <CommandItem
                                    key={option}
                                    value={`${option} slides`}
                                    role="option"
                                    onSelect={() => {
                                        onValueChange(option);
                                        setCustomInput("");
                                        onOpenChange(false);
                                    }}
                                    className="font-syne text-sm font-medium"
                                >
                                    <Check
                                        className={cn(
                                            "mr-2 h-4 w-4",
                                            value === option ? "opacity-100" : "opacity-0"
                                        )}
                                    />
                  {copy.slideCount(option)}
                                </CommandItem>
                            ))}
                        </CommandGroup>
                    </CommandList>
                </Command>
            </PopoverContent>
        </Popover>
    );
};

export function ConfigurationSelects({
    config,
    onConfigChange,
    sourceContentMode = false,
    authoredStyle,
    hasCompanyStandard = false,
    sourceDocumentCanvas = null,
  children,
}: ConfigurationSelectsProps) {
    const [openSlides, setOpenSlides] = useState(false);
    const t = useTranslations("uploadExtras");
  const copy = useUploadComposerCopy();
  const templateHeader = Boolean(config.svgTemplatePin && config.svgTemplateMode === "template-redesign");

    return (
    <div className="flex min-w-0 flex-wrap items-center gap-2">
            {!sourceContentMode ? <SlideCountSelect
                value={config.slides}
                onValueChange={(value) => onConfigChange("slides", value)}
                open={openSlides}
                onOpenChange={setOpenSlides}
      /> : (
        <span className="rounded-xl bg-slate-50 px-3 py-2 text-sm font-medium text-slate-700" data-testid="source-page-count">
          {copy.sourcePages}
        </span>
      )}
      <details className="group/options min-w-0 open:basis-full">
        <summary className="devax-focus flex w-fit cursor-pointer list-none items-center gap-2 rounded-xl px-3 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50">
          {copy.options}
          <ChevronUp aria-hidden="true" className="h-4 w-4 rotate-180 group-open/options:rotate-0" />
        </summary>
        <div className="mt-2 flex min-w-0 flex-wrap items-center gap-3 rounded-xl border border-slate-200 p-3">
                <CanvasSelect
                    config={config}
                    onConfigChange={onConfigChange}
                    sourceContentMode={sourceContentMode}
                    authoredStyle={authoredStyle}
                    hasCompanyStandard={hasCompanyStandard}
                    sourceDocumentCanvas={sourceDocumentCanvas}
                />
          {sourceContentMode || templateHeader ? (
            <p className="text-sm text-slate-600" data-testid="fixed-header-mode">
              {templateHeader ? copy.templateHeader : copy.sourceHeader}
            </p>
          ) : (
            <>
                    <div className="flex flex-wrap items-center gap-2 text-sm text-slate-700">
                            <label htmlFor="svg-common-header-mode">{t("commonHeaderModeLabel")}</label>
                            <select
                                id="svg-common-header-mode"
                                value={config.commonHeaderMode ?? "uniform"}
                                onChange={(event) => onConfigChange("commonHeaderMode", event.target.value)}
                                className="rounded-md border border-slate-200 bg-white px-2 py-1.5"
                            >
                                <option value="uniform">{t("commonHeaderModeUniform")}</option>
                                <option value="reduced">{t("commonHeaderModeReduced")}</option>
                                <option value="free">{t("commonHeaderModeFree")}</option>
                            </select>
                            {hasCommonHeader(config.commonHeaderMode) ? (
                                <label className="flex items-center gap-1.5 whitespace-nowrap">
                                    <input
                                        type="checkbox"
                                        checked={config.commonHeaderCoverException ?? false}
                                        onChange={(event) => onConfigChange("commonHeaderCoverException", event.target.checked)}
                                    />
                                    {t("commonHeaderCoverException")}
                                </label>
                            ) : null}
                    </div>
                    {(config.commonHeaderMode ?? "uniform") === "uniform" ? <CommonHeaderDesignInput config={config} onConfigChange={onConfigChange} /> : null}
            </>
          )}
                <AdvanceSettings
                    config={config}
                    onConfigChange={onConfigChange}
                    sourceContentMode={sourceContentMode}
                />
          {children}
        </div>
      </details>
    </div>
    );
}

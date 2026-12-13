import type { ReactNode } from "react";
import { AlertCircle, Inbox, Loader2 } from "lucide-react";
import { cn } from "@/lib/utils";

const stateIcons = { loading: Loader2, empty: Inbox, error: AlertCircle };

export interface DevaxStateProps {
  kind: keyof typeof stateIcons;
  title: string;
  description?: ReactNode;
  action?: ReactNode;
  compact?: boolean;
  className?: string;
}

export function DevaxState({
  kind,
  title,
  description,
  action,
  compact = false,
  className,
}: DevaxStateProps) {
  const Icon = stateIcons[kind];

  return (
    <div className={cn("devax-state", `devax-state--${kind}`, compact && "devax-state--compact", className)}>
      <span className="devax-state__icon" aria-hidden="true">
        <Icon size={compact ? 16 : 20} />
      </span>
      <div role={kind === "error" ? "alert" : "status"} aria-atomic="true">
        <p className="devax-state__title">{title}</p>
        {description && <div className="devax-state__description">{description}</div>}
      </div>
      {action && <div className="devax-actions devax-state__actions">{action}</div>}
    </div>
  );
}

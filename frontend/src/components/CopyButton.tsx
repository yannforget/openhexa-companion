import { Check, Copy } from "lucide-react";
import { useState } from "react";
import { Button, type ButtonProps } from "@/components/ui/button";

interface CopyButtonProps extends Pick<ButtonProps, "variant" | "size"> {
  value: string;
  /** What is copied, for screen readers. */
  label: string;
  /** Show only the icon, until there is a result to tell. */
  compact?: boolean;
}

export function CopyButton({ value, label, compact = false, variant, size }: CopyButtonProps) {
  const [state, setState] = useState<"idle" | "copied" | "failed">("idle");

  async function handleCopy() {
    try {
      await navigator.clipboard.writeText(value);
      setState("copied");
    } catch {
      // Browsers can block clipboard access. The value stays selectable next to the button.
      setState("failed");
    }
    window.setTimeout(() => setState("idle"), 2000);
  }

  const text = { idle: "Copy", copied: "Copied", failed: "Could not copy" }[state];
  return (
    <Button
      type="button"
      variant={variant}
      size={size}
      aria-label={`${text} ${label}`}
      title={compact ? text : undefined}
      onClick={handleCopy}
    >
      {state === "copied" ? <Check className="h-3.5 w-3.5" /> : <Copy className="h-3.5 w-3.5" />}
      {(!compact || state !== "idle") && text}
    </Button>
  );
}

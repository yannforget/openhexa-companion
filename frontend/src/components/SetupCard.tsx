import { Check, Copy } from "lucide-react";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { DEFAULT_STORAGE_HOST } from "@/lib/utils";

interface SetupCardProps {
  mcpUrl: string;
  skillUrl: string;
}

export function SetupCard({ mcpUrl, skillUrl }: SetupCardProps) {
  return (
    <Card>
      <CardHeader>
        <CardTitle>Connect an AI client</CardTitle>
        <CardDescription>
          Connect once over OAuth. Clients receive short-lived tokens, never your raw OpenHEXA
          workspace tokens.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4 text-sm">
        <ol className="list-decimal space-y-3 pl-5">
          <li>
            Add a remote MCP server (connector / integration) with this URL:
            <CopyValue value={mcpUrl} />
            <p className="mt-1 text-xs text-muted-foreground">
              Uses Streamable HTTP and OAuth — no API key to enter.
            </p>
          </li>
          <li>
            Approve access on the connect page by entering your workspace slug, token and
            permission preset.
          </li>
          <li>
            Optional: if your app runs code in the cloud, allow these hosts in its network settings.
            On a Team or Enterprise plan, an admin may need to do it.
            <CopyValue value={new URL(mcpUrl).hostname} />
            <p className="mt-1 text-xs text-muted-foreground">
              To use the <code>hexa</code> command.
            </p>
            <CopyValue value={DEFAULT_STORAGE_HOST} />
            <p className="mt-1 text-xs text-muted-foreground">
              To read dataset files. If your OpenHEXA stores files elsewhere, allow that host
              instead.
            </p>
          </li>
        </ol>
        <p className="text-xs text-muted-foreground">
          For best results, install the{" "}
          <a
            href={skillUrl}
            target="_blank"
            rel="noopener noreferrer"
            className="text-primary underline-offset-4 hover:underline"
          >
            openhexa-companion skill
          </a>
          . Tokens are stored encrypted on this server; revoke them in OpenHEXA when no longer
          needed.
        </p>
      </CardContent>
    </Card>
  );
}

function CopyValue({ value }: { value: string }) {
  const [copied, setCopied] = useState(false);

  async function handleCopy() {
    await navigator.clipboard.writeText(value);
    setCopied(true);
    setTimeout(() => setCopied(false), 1800);
  }

  return (
    <div className="mt-2 flex items-center gap-2 rounded-md border border-border bg-muted px-3 py-2">
      <code className="min-w-0 flex-1 break-all font-mono text-xs">{value}</code>
      <Button
        type="button"
        variant="outline"
        size="sm"
        aria-label={copied ? `Copied ${value}` : `Copy ${value}`}
        onClick={handleCopy}
      >
        {copied ? <Check className="h-3.5 w-3.5" /> : <Copy className="h-3.5 w-3.5" />}
        {copied ? "Copied" : "Copy"}
      </Button>
    </div>
  );
}

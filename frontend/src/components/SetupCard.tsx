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
          Your OpenHEXA workspace tokens are stored encrypted on this server and are never shared with
          the clients you connect.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4 text-sm">
        <ol className="list-decimal space-y-3 pl-5">
          <li>
            Add a remote MCP server, often called a connector, to your AI client with this URL:
            <CopyValue value={mcpUrl} />
            <p className="mt-1 text-xs text-muted-foreground">
              You will be asked to sign in, so no API key is needed.
            </p>
          </li>
          <li>
            Sign in from your AI client, then select the workspaces you want to give it access to.
          </li>
          <li>
            If your AI client runs code in a cloud sandbox, allow the sandbox to connect to the
            following hosts. On Team and Enterprise plans, this is usually done by an admin.
            <CopyValue value={new URL(mcpUrl).hostname} />
            <p className="mt-1 text-xs text-muted-foreground">
              Required to run <code>hexa</code> commands.
            </p>
            <CopyValue value={DEFAULT_STORAGE_HOST} />
            <p className="mt-1 text-xs text-muted-foreground">
              Required to read dataset files. Some OpenHEXA instances store their files on a different
              host.
            </p>
          </li>
        </ol>
        <p className="text-xs text-muted-foreground">
          We also recommend installing the{" "}
          <a
            href={skillUrl}
            target="_blank"
            rel="noopener noreferrer"
            className="text-primary underline-offset-4 hover:underline"
          >
            openhexa-companion skill
          </a>
          , which helps AI clients work with OpenHEXA.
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

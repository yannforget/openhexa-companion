import { Check, Copy } from "lucide-react";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";

interface SetupCardProps {
  mcpUrl: string;
  skillUrl: string;
}

export function SetupCard({ mcpUrl, skillUrl }: SetupCardProps) {
  const [copied, setCopied] = useState(false);

  async function handleCopy() {
    await navigator.clipboard.writeText(mcpUrl);
    setCopied(true);
    setTimeout(() => setCopied(false), 1800);
  }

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
            <div className="mt-2 flex items-center gap-2 rounded-md border border-border bg-muted px-3 py-2">
              <code className="flex-1 truncate font-mono text-xs">{mcpUrl}</code>
              <Button type="button" variant="outline" size="sm" onClick={handleCopy}>
                {copied ? <Check className="h-3.5 w-3.5" /> : <Copy className="h-3.5 w-3.5" />}
                {copied ? "Copied" : "Copy"}
              </Button>
            </div>
            <p className="mt-1 text-xs text-muted-foreground">
              Uses Streamable HTTP and OAuth — no API key to enter.
            </p>
          </li>
          <li>
            Approve access on the connect page by entering your workspace slug, token and
            permission preset.
          </li>
          <li>
            To analyse dataset files in a code sandbox, allow egress to{" "}
            <code className="rounded bg-muted px-1 py-0.5 text-xs">storage.googleapis.com</code>{" "}
            (or your OpenHEXA storage host).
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
            openhexa-cli / openhexa-mcp skills
          </a>
          . Tokens are stored encrypted on this server; revoke them in OpenHEXA when no longer
          needed.
        </p>
      </CardContent>
    </Card>
  );
}

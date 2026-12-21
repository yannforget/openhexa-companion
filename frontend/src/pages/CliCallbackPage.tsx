import { Check, Copy } from "lucide-react";
import { useState } from "react";
import { Layout } from "@/components/Layout";
import { Alert } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";

export function CliCallbackPage() {
  const params = new URLSearchParams(window.location.search);
  const code = params.get("code") ?? "";
  const state = params.get("state") ?? "";
  const error = params.get("error") ?? "";
  const [copied, setCopied] = useState(false);

  const payload = code && state ? `${code}.${state}` : "";

  async function handleCopy() {
    if (!payload) return;
    await navigator.clipboard.writeText(payload);
    setCopied(true);
    window.setTimeout(() => setCopied(false), 2000);
  }

  return (
    <Layout title="Finish CLI login">
      {error && (
        <Alert>
          {error === "access_denied"
            ? "Authorization was cancelled. You can close this tab."
            : `Authorization failed: ${error}`}
        </Alert>
      )}

      {!error && !payload && (
        <Alert>Missing authorization code. Run `hexa auth login` again from your terminal.</Alert>
      )}

      {payload && (
        <Card>
          <CardHeader>
            <CardTitle>Paste this code into your terminal</CardTitle>
            <CardDescription>
              Copy the one-time authorization code below and paste it into the waiting{" "}
              <code className="text-xs">hexa auth login</code> prompt. It expires in 5 minutes and
              can only be used once.
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-4">
            <div className="flex items-center gap-2">
              <code className="flex-1 overflow-x-auto rounded-md border border-border bg-muted px-3 py-2 font-mono text-xs break-all select-all">
                {payload}
              </code>
              <Button type="button" onClick={handleCopy}>
                {copied ? <Check className="h-4 w-4" /> : <Copy className="h-4 w-4" />}
                {copied ? "Copied" : "Copy"}
              </Button>
            </div>
            <p className="text-xs text-muted-foreground">
              Once your terminal confirms login, you can close this tab.
            </p>
          </CardContent>
        </Card>
      )}
    </Layout>
  );
}

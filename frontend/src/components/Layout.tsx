import { type ReactNode, useEffect } from "react";
import { Button } from "@/components/ui/button";

export const APP_NAME = "OpenHEXA Companion";

interface LayoutProps {
  title: string;
  userEmail?: string | null;
  version?: string | null;
  onLogout?: () => void;
  children: ReactNode;
}

export function Layout({ title, userEmail, version, onLogout, children }: LayoutProps) {
  useEffect(() => {
    document.title = title === APP_NAME ? APP_NAME : `${title} · ${APP_NAME}`;
  }, [title]);

  return (
    <div className="min-h-screen flex flex-col">
      <header className="border-t-3 border-b border-t-brand border-b-border bg-card">
        <div className="mx-auto flex w-full max-w-3xl flex-wrap items-center justify-between gap-x-4 gap-y-2 px-6 py-4">
          <div className="flex items-center gap-3">
            <img src="/logo.svg" alt="" className="h-7 w-7" />
            <div>
              <h1 className="text-base font-semibold leading-tight">{title}</h1>
            </div>
          </div>
          {userEmail && onLogout && (
            <div className="flex w-full min-w-0 items-center justify-between gap-3 text-sm text-muted-foreground sm:w-auto">
              <span className="min-w-0 truncate">
                <span className="hidden sm:inline">Signed in as </span>
                <strong className="text-foreground">{userEmail}</strong>
              </span>
              <Button variant="ghost" size="sm" onClick={onLogout}>
                Sign out
              </Button>
            </div>
          )}
        </div>
      </header>

      <main className="mx-auto w-full max-w-3xl flex-1 space-y-6 px-6 py-8">{children}</main>

      <footer className="border-t border-border py-4 text-center text-xs text-muted-foreground">
        {APP_NAME}{version ? ` v${version}` : ""}
      </footer>
    </div>
  );
}

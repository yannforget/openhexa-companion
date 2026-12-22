import { APP_NAME, Layout } from "@/components/Layout";

export function NotFoundPage() {
  return (
    <Layout title="Page not found">
      <p className="text-sm text-muted-foreground">
        There is no page at this address. You can go to{" "}
        <a href="/account" className="text-primary underline underline-offset-4">
          your account page
        </a>{" "}
        to manage {APP_NAME}.
      </p>
    </Layout>
  );
}

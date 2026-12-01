import Link from "next/link";

export default function NotFound() {
  return (
    <div className="p-6 measure">
      <h1 className="text-title-page">Page not found</h1>
      <p className="text-body-long text-secondary mt-2">This address does not match any module. Use the menu, press ⌘K, or go back to the Command Center.</p>
      <Link href="/" className="inline-block mt-4 text-body text-accent-fg underline underline-offset-2">
        Open Command Center
      </Link>
    </div>
  );
}

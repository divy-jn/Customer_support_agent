"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useRef } from "react";
import { signOut } from "../lib/supabase-auth";

const staffNavigation = [
  { href: "/agent", label: "Overview" },
  { href: "/agent/sessions", label: "Live Sessions" },
  { href: "/agent/tickets", label: "Tickets" },
  { href: "/agent/customers", label: "Customers" },
  { href: "/agent/products", label: "Products" },
];

const adminNavigation = [
  { href: "/admin", label: "System Health" },
  { href: "/admin/logs", label: "Activity Logs" },
  { href: "/admin/knowledge", label: "Knowledge Base" },
  { href: "/admin/settings", label: "Settings" },
];

function WorkspaceNavigation({ admin, onNavigate }) {
  const pathname = usePathname();
  const items = admin ? adminNavigation : staffNavigation;

  return (
    <>
      <nav aria-label={admin ? "Administration" : "Support workspace"} className="grid gap-1">
        {items.map(({ href, label }) => (
          <Link key={href} href={href} aria-current={pathname === href ? "page" : undefined}
            onClick={onNavigate} className="workspace-link">
            {label}
          </Link>
        ))}
      </nav>
      <div className="mt-auto grid gap-1 border-t border-[var(--border)] pt-3">
        {admin && <Link className="workspace-link" href="/agent" onClick={onNavigate}>Support workspace</Link>}
        <Link className="workspace-link" href="/" target="_blank" rel="noopener" onClick={onNavigate}>
          Customer chat<span className="sr-only"> (opens in a new tab)</span>
        </Link>
        <button type="button" className="workspace-link w-full text-left" onClick={() => signOut("staff")}>
          Sign out
        </button>
      </div>
    </>
  );
}

export default function WorkspaceShell({ admin = false, children }) {
  const mobileMenu = useRef(null);
  const menuTrigger = useRef(null);
  const title = admin ? "Administration" : "Support workspace";

  function closeMenu() {
    mobileMenu.current?.close();
  }

  return (
    <div className="min-h-dvh lg:pl-56">
      <a className="sr-only focus:not-sr-only focus:fixed focus:top-2 focus:left-2 focus:z-[60] focus:rounded-md focus:bg-[var(--bg-card)] focus:p-3"
        href="#workspace-content">
        Skip to content
      </a>
      <aside className="fixed inset-y-0 left-0 z-30 hidden w-56 flex-col gap-5 overflow-y-auto border-r border-[var(--border)] bg-[var(--bg-secondary)] p-4 lg:flex">
        <div className="border-b border-[var(--border)] px-2 pb-4">
          <div className="text-base font-semibold tracking-tight">Support Team</div>
          <div className="mt-1 text-sm text-[var(--text-secondary)]">{title}</div>
        </div>
        <WorkspaceNavigation admin={admin} />
      </aside>
      <header className="workspace-mobile-header sticky top-0 z-30 flex items-center justify-between gap-2 border-b border-[var(--border)] bg-[var(--bg-secondary)] px-4 lg:hidden">
        <span className="truncate text-sm font-semibold">{title}</span>
        <button type="button" ref={menuTrigger} className="btn-secondary px-3 py-2 text-sm"
          aria-haspopup="dialog" onClick={() => mobileMenu.current?.showModal()}>
          Menu
        </button>
      </header>
      <dialog ref={mobileMenu} aria-labelledby="workspace-menu-title"
        onClose={() => menuTrigger.current?.focus()}
        className="m-0 h-dvh max-h-dvh w-[min(18rem,90vw)] max-w-none border-r border-[var(--border)] bg-[var(--bg-secondary)] text-[var(--text-primary)] backdrop:bg-black/60">
        <div className="flex min-h-full flex-col gap-4 p-4">
          <div className="flex items-center justify-between gap-3">
            <h2 id="workspace-menu-title" className="font-semibold">{title}</h2>
            <button type="button" className="btn-secondary px-3 py-2 text-sm" onClick={closeMenu}>Close</button>
          </div>
          <WorkspaceNavigation admin={admin} onNavigate={closeMenu} />
        </div>
      </dialog>
      <main id="workspace-content" tabIndex={-1} className="min-w-0">{children}</main>
    </div>
  );
}

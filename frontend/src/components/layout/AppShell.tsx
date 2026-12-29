import { KeyRound, LogOut, Menu, QrCode, X } from "lucide-react";
import { useState } from "react";
import { NavLink, Outlet } from "react-router-dom";

import { BranchSelector } from "@/components/layout/BranchSelector";
import { SidebarNav } from "@/components/layout/SidebarNav";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { useAuth } from "@/features/auth/useAuth";

export function AppShell() {
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);
  const { user, logout } = useAuth();

  return (
    <div className="flex min-h-screen bg-background text-foreground">
      {/* Desktop Sidebar */}
      <aside className="no-print hidden w-60 shrink-0 border-r bg-card sticky top-0 h-screen md:flex md:flex-col">
        <div className="flex h-14 items-center border-b px-4">
          <div className="flex flex-col">
            <span className="text-sm font-bold tracking-tight">Qistarah Inventory</span>
            <span className="text-[11px] text-muted-foreground">Operations &amp; Traceability</span>
          </div>
        </div>
        <nav className="flex-1 space-y-1 overflow-y-auto overscroll-contain p-3" aria-label="Main navigation">
          <SidebarNav />
        </nav>
      </aside>

      {/* Mobile Drawer */}
      {mobileMenuOpen && (
        <div className="no-print fixed inset-0 z-50 flex md:hidden">
          <div
            className="fixed inset-0 bg-foreground/30"
            onClick={() => setMobileMenuOpen(false)}
          />
          <aside className="relative z-10 flex w-64 flex-col border-r bg-card">
            <div className="flex h-14 items-center justify-between border-b px-4">
              <span className="text-sm font-bold">Qistarah Inventory</span>
              <Button
                variant="ghost"
                size="icon"
                onClick={() => setMobileMenuOpen(false)}
                aria-label="Close navigation menu"
              >
                <X className="h-4 w-4" />
              </Button>
            </div>
            <nav className="flex-1 space-y-1 overflow-y-auto overscroll-contain p-3">
              <SidebarNav onNavigate={() => setMobileMenuOpen(false)} />
            </nav>
          </aside>
        </div>
      )}

      {/* Main Content */}
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="no-print flex h-14 items-center justify-between border-b bg-card px-4 md:px-6">
          <div className="flex items-center gap-2">
            <Button
              variant="ghost"
              size="icon"
              className="md:hidden"
              onClick={() => setMobileMenuOpen(true)}
              aria-label="Open navigation menu"
            >
              <Menu className="h-4 w-4" />
            </Button>
            <span className="hidden text-sm font-medium text-muted-foreground xl:inline">
              Internal Inventory &amp; Manufacturing System
            </span>
          </div>
          <div className="flex items-center gap-1.5 sm:gap-3">
            <BranchSelector />
            <NavLink to="/scanner">
              <Button variant="outline" size="sm" aria-label="Quick Scan">
                <QrCode className="h-3.5 w-3.5" />
                <span className="hidden sm:inline">Quick Scan</span>
              </Button>
            </NavLink>
            {user && (
              <div className="flex items-center gap-1 border-l pl-1.5 sm:gap-2 sm:pl-3">
                <div className="hidden text-right lg:block">
                  <div className="text-xs font-medium leading-tight">{user.full_name}</div>
                  <div className="text-[11px] text-muted-foreground">{user.username}</div>
                </div>
                <Badge variant="outline" className="hidden sm:inline-flex">
                  {user.role.name}
                </Badge>
                <Button variant="ghost" size="sm" asChild title="Change password">
                  <NavLink to="/change-password" aria-label="Change password">
                    <KeyRound className="h-4 w-4" />
                  </NavLink>
                </Button>
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={logout}
                  title="Sign out"
                >
                  <LogOut className="h-4 w-4" />
                </Button>
              </div>
            )}
          </div>
        </header>
        <main className="flex-1 p-4 md:p-6">
          <Outlet />
        </main>
      </div>
    </div>
  );
}

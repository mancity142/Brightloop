import { NavLink, Outlet, useNavigate } from "react-router-dom";

import { Moon, Sun } from "lucide-react";
import { useState } from "react";

import { useAuth } from "../auth/AuthContext";

/** Current theme from the pre-paint bootstrap in index.html. */
function currentTheme(): "light" | "dark" {
  return document.documentElement.dataset.theme === "dark" ? "dark" : "light";
}

export function Layout() {
  const { user, logout } = useAuth();
  const navigate = useNavigate();
  const [theme, setTheme] = useState(currentTheme);

  const isStaff = user !== null && (user.role === "admin" || user.role === "staff");
  const isAdmin = user !== null && user.role === "admin";

  const links = [
    ...(isStaff
      ? [
          { to: "/admin", label: "Dashboard" },
          { to: "/admin/analytics", label: "SaaS analytics" },
          { to: "/admin/catalog", label: "Catalog" },
          { to: "/admin/quotes", label: "Quotes" },
          { to: "/admin/subscriptions", label: "Subscriptions" },
          { to: "/admin/invoices", label: "Invoices" },
          { to: "/admin/discounts", label: "Discounts" },
          { to: "/admin/reconciliation", label: "Reconciliation" },
          { to: "/admin/intelligence", label: "Intelligence" },
          { to: "/admin/churn-model", label: "Model lifecycle" },
          { to: "/admin/alerts", label: "Alerts" },
        ]
      : []),
    // Users page is admin-only end to end (Phase 32): the backend refuses
    // staff on /admin/users and the GDPR endpoints.
    ...(isAdmin ? [{ to: "/admin/users", label: "Users" }] : []),
    // The audit trail is admin-only server-side (Phase 59).
    ...(isAdmin ? [{ to: "/admin/audit", label: "Audit" }] : []),
    ...(user !== null && !isStaff
      ? [
          { to: "/app/subscriptions", label: "My subscriptions" },
          { to: "/app/invoices", label: "My invoices" },
          { to: "/app/payment-methods", label: "Payment methods" },
          { to: "/app/data", label: "My data" },
        ]
      : []),
  ];

  async function onLogout() {
    await logout();
    navigate("/login");
  }

  return (
    <div className="shell">
      <header className="topbar">
        <span className="brand">Brightloop Billing</span>
        <nav>
          {links.map((link) => (
            <NavLink
              key={link.to}
              to={link.to}
              className={({ isActive }) => (isActive ? "active" : undefined)}
            >
              {link.label}
            </NavLink>
          ))}
        </nav>
        <span className="spacer" />
        <button
          type="button"
          className="icon-btn"
          aria-label={theme === "dark" ? "Switch to light theme" : "Switch to dark theme"}
          title={theme === "dark" ? "Light theme" : "Dark theme"}
          onClick={() => {
            const next = theme === "dark" ? "light" : "dark";
            document.documentElement.dataset.theme = next;
            localStorage.setItem("bl-theme", next);
            setTheme(next);
          }}
        >
          {theme === "dark" ? <Sun size={15} /> : <Moon size={15} />}
        </button>
        {user !== null && (
          <span className="user-chip">
            {user.email} ({user.role})
            <button type="button" className="link" onClick={onLogout}>
              Log out
            </button>
          </span>
        )}
      </header>
      <main>
        <Outlet />
      </main>
    </div>
  );
}

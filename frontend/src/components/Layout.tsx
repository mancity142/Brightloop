import { NavLink, Outlet, useNavigate } from "react-router-dom";

import { useAuth } from "../auth/AuthContext";

export function Layout() {
  const { user, logout } = useAuth();
  const navigate = useNavigate();

  const isStaff = user !== null && (user.role === "admin" || user.role === "staff");
  const isAdmin = user !== null && user.role === "admin";

  const links = [
    ...(isStaff
      ? [
          { to: "/admin", label: "Dashboard" },
          { to: "/admin/catalog", label: "Catalog" },
          { to: "/admin/quotes", label: "Quotes" },
          { to: "/admin/subscriptions", label: "Subscriptions" },
          { to: "/admin/invoices", label: "Invoices" },
          { to: "/admin/discounts", label: "Discounts" },
          { to: "/admin/reconciliation", label: "Reconciliation" },
        ]
      : []),
    // Users page is admin-only end to end (Phase 32): the backend refuses
    // staff on /admin/users and the GDPR endpoints.
    ...(isAdmin ? [{ to: "/admin/users", label: "Users" }] : []),
    ...(user !== null && !isStaff
      ? [
          { to: "/app/subscriptions", label: "My subscriptions" },
          { to: "/app/invoices", label: "My invoices" },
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

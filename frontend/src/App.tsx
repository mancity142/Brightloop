import { Navigate, Route, Routes } from "react-router-dom";

import { useAuth } from "./auth/AuthContext";
import { Layout } from "./components/Layout";
import { ForgotPassword } from "./pages/ForgotPassword";
import { Login } from "./pages/Login";
import { Register } from "./pages/Register";
import { ResetPassword } from "./pages/ResetPassword";
import { AdminAudit } from "./pages/admin/AdminAudit";
import { AdminAnalytics } from "./pages/admin/AdminAnalytics";
import { AdminAlerts } from "./pages/admin/AdminAlerts";
import { AdminCatalog } from "./pages/admin/AdminCatalog";
import { AdminChurnModel } from "./pages/admin/AdminChurnModel";
import { AdminCustomer360 } from "./pages/admin/AdminCustomer360";
import { AdminDashboard } from "./pages/admin/AdminDashboard";
import { AdminDiscounts } from "./pages/admin/AdminDiscounts";
import { AdminInvoices } from "./pages/admin/AdminInvoices";
import { AdminIntelligence } from "./pages/admin/AdminIntelligence";
import { AdminQuotes } from "./pages/admin/AdminQuotes";
import { AdminReconciliation } from "./pages/admin/AdminReconciliation";
import { AdminSubscriptions } from "./pages/admin/AdminSubscriptions";
import { AdminUsers } from "./pages/admin/AdminUsers";
import { CustomerData } from "./pages/customer/CustomerData";
import { CustomerInvoices } from "./pages/customer/CustomerInvoices";
import { CustomerPaymentMethods } from "./pages/customer/CustomerPaymentMethods";
import { CustomerSubscriptions } from "./pages/customer/CustomerSubscriptions";

function RequireRole({
  roles,
  children,
}: {
  roles: string[];
  children: React.ReactNode;
}) {
  const { user, loading } = useAuth();
  if (loading) return <p className="muted">Loading…</p>;
  if (user === null) return <Navigate to="/login" replace />;
  if (!roles.includes(user.role)) {
    return <p className="error-text">You do not have access to this page.</p>;
  }
  return children;
}

function Home() {
  const { user } = useAuth();
  if (user === null) return <Navigate to="/login" replace />;
  return <Navigate to={user.role === "customer" ? "/app/subscriptions" : "/admin"} replace />;
}

function AdminIntelligenceRoute() {
  const { user } = useAuth();
  return <AdminIntelligence canReview={user?.role === "admin"} />;
}

function AdminChurnModelRoute() {
  const { user } = useAuth();
  return <AdminChurnModel canReview={user?.role === "admin"} />;
}

export default function App() {
  return (
    <Routes>
      <Route element={<Layout />}>
        <Route path="/" element={<Home />} />
        <Route path="/login" element={<Login />} />
        <Route path="/register" element={<Register />} />
        <Route
          path="/admin"
          element={
            <RequireRole roles={["admin", "staff"]}>
              <AdminDashboard />
            </RequireRole>
          }
        />
        <Route
          path="/admin/analytics"
          element={
            <RequireRole roles={["admin", "staff"]}>
              <AdminAnalytics />
            </RequireRole>
          }
        />
        <Route
          path="/admin/catalog"
          element={
            <RequireRole roles={["admin", "staff"]}>
              <AdminCatalog />
            </RequireRole>
          }
        />
        <Route
          path="/admin/quotes"
          element={
            <RequireRole roles={["admin", "staff"]}>
              <AdminQuotes />
            </RequireRole>
          }
        />
        <Route
          path="/admin/subscriptions"
          element={
            <RequireRole roles={["admin", "staff"]}>
              <AdminSubscriptions />
            </RequireRole>
          }
        />
        <Route
          path="/admin/invoices"
          element={
            <RequireRole roles={["admin", "staff"]}>
              <AdminInvoices />
            </RequireRole>
          }
        />
        <Route
          path="/admin/discounts"
          element={
            <RequireRole roles={["admin", "staff"]}>
              <AdminDiscounts />
            </RequireRole>
          }
        />
        <Route
          path="/admin/reconciliation"
          element={
            <RequireRole roles={["admin", "staff"]}>
              <AdminReconciliation />
            </RequireRole>
          }
        />
        <Route
          path="/admin/users"
          element={
            <RequireRole roles={["admin"]}>
              <AdminUsers />
            </RequireRole>
          }
        />
        <Route
          path="/admin/customers/:customerId"
          element={
            <RequireRole roles={["admin"]}>
              <AdminCustomer360 />
            </RequireRole>
          }
        />
        <Route
          path="/admin/alerts"
          element={
            <RequireRole roles={["admin", "staff"]}>
              <AdminAlerts />
            </RequireRole>
          }
        />
        <Route
          path="/admin/audit"
          element={
            <RequireRole roles={["admin"]}>
              <AdminAudit />
            </RequireRole>
          }
        />
        <Route
          path="/admin/intelligence"
          element={
            <RequireRole roles={["admin", "staff"]}>
              <AdminIntelligenceRoute />
            </RequireRole>
          }
        />
        <Route
          path="/admin/churn-model"
          element={
            <RequireRole roles={["admin", "staff"]}>
              <AdminChurnModelRoute />
            </RequireRole>
          }
        />
        <Route
          path="/app/subscriptions"
          element={
            <RequireRole roles={["customer"]}>
              <CustomerSubscriptions />
            </RequireRole>
          }
        />
        <Route
          path="/app/invoices"
          element={
            <RequireRole roles={["customer"]}>
              <CustomerInvoices />
            </RequireRole>
          }
        />
        <Route
          path="/app/payment-methods"
          element={
            <RequireRole roles={["customer"]}>
              <CustomerPaymentMethods />
            </RequireRole>
          }
        />
        <Route
          path="/app/data"
          element={
            <RequireRole roles={["customer"]}>
              <CustomerData />
            </RequireRole>
          }
        />
        <Route
          path="/forgot-password"
          element={<ForgotPassword />}
        />
        {/* Public: the emailed token is the proof, not a session. */}
        <Route path="/reset-password" element={<ResetPassword />} />
        <Route path="*" element={<p className="muted">Page not found.</p>} />
      </Route>
    </Routes>
  );
}

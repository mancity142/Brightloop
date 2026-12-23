"""Registers every ORM model module so Alembic autogenerate sees all tables."""

import app.core.stock_ledger  # noqa: F401  (installs the stock-ledger trigger)
from app.models.alert_event import AlertEvent  # noqa: F401
from app.models.alert_paging import (  # noqa: F401
    AlertPagingDelivery,
    AlertPagingStatus,
)
from app.models.audit import AuditLog  # noqa: F401
from app.models.cancellation import (  # noqa: F401
    CancellationFeedback,
    CancellationReason,
    RetentionSaveAction,
)
from app.models.catalog import (  # noqa: F401
    IntervalUnit,
    Plan,
    PlanFeature,
    PlanStatus,
    Price,
    Product,
    ProductVariant,
    StockMovement,
    StockMovementReason,
    TaxRate,
    UsagePrice,
)
from app.models.churn import ChurnRiskSnapshot, ChurnTier  # noqa: F401
from app.models.churn_evaluation import (  # noqa: F401
    ChurnEvaluationRun,
    ChurnPromotionDecision,
    ChurnPromotionReview,
)
from app.models.churn_model import (  # noqa: F401
    ChurnModelArtifact,
    ChurnPredictionLog,
)
from app.models.consents import Consent, ConsentType  # noqa: F401
from app.models.copilot_actions import (  # noqa: F401
    CopilotActionKind,
    CopilotActionProposal,
    CopilotActionStatus,
)
from app.models.discounts import (  # noqa: F401
    Discount,
    DiscountDuration,
    DiscountType,
)
from app.models.dunning import DunningAttempt, DunningKind  # noqa: F401
from app.models.idempotency import IdempotencyKey  # noqa: F401
from app.models.invoices import (  # noqa: F401
    DocumentCounter,
    Invoice,
    InvoiceLineItem,
    InvoiceStatus,
)
from app.models.login_lockout import LoginLockout  # noqa: F401
from app.models.outbox import OutboxEmail, OutboxStatus  # noqa: F401
from app.models.payments import (  # noqa: F401
    CreditNoteLine,
    DeclineClass,
    Payment,
    PaymentMethod,
    PaymentMethodKind,
    PaymentStatus,
    Refund,
    SavedPaymentMethodStatus,
)
from app.models.plan_changes import (  # noqa: F401
    PlanChangeKind,
    SubscriptionPlanChange,
)
from app.models.quotes import (  # noqa: F401
    Quote,
    QuoteLineItem,
    QuoteStatus,
    QuoteTemplate,
    QuoteTemplateLineItem,
)
from app.models.recognition import (  # noqa: F401
    RevenueScheduleAdjustment,
    RevenueScheduleEntry,
)
from app.models.reconciliation import (  # noqa: F401
    BankStatement,
    BankStatementRow,
    StatementRowStatus,
)
from app.models.subscriptions import Subscription, SubscriptionStatus  # noqa: F401
from app.models.usage import UsageEvent  # noqa: F401
from app.models.usage_billing import UsageCharge  # noqa: F401
from app.models.user import (  # noqa: F401
    PasswordResetToken,
    User,
    UserRole,
)
from app.models.webhooks import (  # noqa: F401
    WebhookDelivery,
    WebhookDeliveryStatus,
    WebhookEndpoint,
    WebhookEvent,
)

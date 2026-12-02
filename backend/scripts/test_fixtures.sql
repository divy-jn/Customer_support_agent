-- ============================================================================
-- IntelliSupport — Deterministic Test Fixtures Bootstrap
-- ============================================================================
-- PURPOSE:
--   Populates baseline test records (customers, products, orders) required by
--   real PostgreSQL concurrency, idempotency, outbox, and reconciliation tests.
--
-- CAUTION:
--   DO NOT run this script against production Supabase or live customer data.
--   These records are strictly synthetic test fixtures for integration suites.
-- ============================================================================

-- 1. Baseline Test Customers
-- Satisfies foreign key constraints for customer-scoped tests
INSERT INTO customers (id, name, email) VALUES
    (1, 'Test Customer One', 'customer1@test.local'),
    (2, 'Test Customer Two', 'customer2@test.local'),
    (3, 'Test Customer Three', 'customer3@test.local'),
    (4, 'Test Customer Four', 'customer4@test.local'),
    (5, 'Test Customer Five', 'customer5@test.local'),
    (6, 'Test Customer Six', 'customer6@test.local'),
    (10, 'Test Customer Ten', 'customer10@test.local'),
    (999, 'Test Customer 999', 'customer999@test.local'),
    (9999, 'Test Customer 9999', 'customer9999@test.local')
ON CONFLICT (id) DO NOTHING;

-- 2. Baseline Test Products
INSERT INTO products (id, sku, name, category, price, stock, warranty_months, in_box_accessories, description) VALUES
    (1, 'TEST-01', 'Test Product', 'electronics', 100.00, 50, 12, ARRAY['Power Adapter'], 'Standard test product. 1-year warranty.')
ON CONFLICT (id) DO NOTHING;

-- 3. Baseline Test Orders
-- Statuses match state expectations in test_idempotency_real and test_postgres_concurrency_real
INSERT INTO orders (id, customer_id, product_id, order_date, status, tracking_number, processing_started_at, shipped_at, delivered_at) VALUES
    (888, 1, 1, NOW() - INTERVAL '5 days', 'cancelled', 'TRK-888', NULL, NULL, NULL),
    (999, 1, 1, NOW() - INTERVAL '1 hour', 'active', 'TRK-999', NULL, NULL, NULL),
    (1001, 1, 1, NOW() - INTERVAL '1 hour', 'active', 'TRK-1001', NULL, NULL, NULL),
    (4004, 1, 1, NOW() - INTERVAL '4 days', 'delivered', 'TRK-4004', NOW() - INTERVAL '3 days', NOW() - INTERVAL '2 days', NOW() - INTERVAL '1 day')
ON CONFLICT (id) DO NOTHING;

-- 4. Synchronize auto-increment sequences past hardcoded IDs
SELECT setval(pg_get_serial_sequence('customers', 'id'), coalesce(max(id), 1)) FROM customers;
SELECT setval(pg_get_serial_sequence('products', 'id'), coalesce(max(id), 1)) FROM products;
SELECT setval(pg_get_serial_sequence('orders', 'id'), coalesce(max(id), 1)) FROM orders;

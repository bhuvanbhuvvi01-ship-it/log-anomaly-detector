import type { LogFormat } from './api';

/** One small example per format for the "Send logs" form. */
export const EXAMPLES: Record<Exclude<LogFormat, 'auto' | 'apache'>, { service: string; lines: string }> = {
  nginx: {
    service: 'edge-nginx',
    lines: [
      '10.0.4.21 - - [06/Dec/2026:14:02:11 +0000] "POST /api/checkout HTTP/1.1" 503 182 "-" "Mozilla/5.0" 30.004',
      '10.0.4.22 - - [06/Dec/2026:14:02:12 +0000] "GET /api/products/4411 HTTP/1.1" 200 5120 "-" "Mozilla/5.0" 0.041',
    ].join('\n'),
  },
  json: {
    service: 'checkout-service',
    lines: [
      '{"timestamp":"2026-12-06T14:02:11Z","level":"error","message":"Order service call failed: 503 Service Unavailable","path":"/api/checkout","method":"POST","status":503}',
      '{"timestamp":"2026-12-06T14:02:12Z","level":"info","message":"Checkout completed order_id=88121 total=54.20"}',
    ].join('\n'),
  },
  syslog: {
    service: 'inventory-service',
    lines: [
      '<131>1 2026-12-06T14:02:11.000Z inventory-2 inventory-service - - - Upstream catalog-db timed out after 5000 ms',
      '<38>Dec  6 14:02:12 auth-1 auth-service[812]: User 4411 logged in from 10.1.2.3',
    ].join('\n'),
  },
  plain: {
    service: 'orders-service',
    lines: [
      '2026-12-06 14:02:11.120 ERROR 1 --- [exec-12] c.s.orders.Guard : Could not acquire connection from pool HikariPool-1 after 30000ms',
      'java.sql.SQLTransientConnectionException: HikariPool-1 - Connection is not available',
      '\tat com.shop.orders.OrderRepository.save(OrderRepository.java:57)',
    ].join('\n'),
  },
};

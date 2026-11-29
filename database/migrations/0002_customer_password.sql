-- 0002: customer portal accounts. Adds the password column to customers.
-- Safe to run on an existing database; seeded rows keep NULL and simply cannot log in.
ALTER TABLE customers ADD COLUMN IF NOT EXISTS password_hash VARCHAR(255);

-- 002: развитие схемы при уже существующих данных.
--   profiles.dependents          число иждивенцев (пока в формулу оценки не входит, хранится и возвращается API)
--   country_indicators.min_income_usd  минимальный ожидаемый доход, который требует виза (включает правило entry)
-- Старые строки не теряются: у профилей dependents = 0, у показателей min_income_usd = NULL («условия нет»).
-- Миграция выполняется в одной транзакции (scripts/migrate.py): при ошибке схема остаётся как была.

ALTER TABLE profiles
    ADD COLUMN dependents INT NOT NULL DEFAULT 0 CHECK (dependents BETWEEN 0 AND 20);

ALTER TABLE country_indicators
    ADD COLUMN min_income_usd NUMERIC(12,2) CHECK (min_income_usd >= 0);

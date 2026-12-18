-- 004: условия въезда зависят от гражданства, а не только от страны назначения.
-- Таблица entry_rules: одна строка = (страна назначения, гражданство, дата снятия).
-- Старые столбцы entry_type, visa_free_days, min_*_usd в country_indicators остаются: это «общее правило страны»,
-- оно используется только для стран, у которых в entry_rules нет ни одной строки (прежние данные продолжают считаться как раньше).
-- entry_type = 'citizen': человек гражданин страны назначения, виза не нужна.
-- Миграция выполняется в одной транзакции (scripts/migrate.py): при ошибке схема остаётся как была.

CREATE TABLE entry_rules (
    id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    country_id      BIGINT        NOT NULL REFERENCES countries (id),
    citizenship     CHAR(2)       NOT NULL CHECK (citizenship ~ '^[A-Z]{2}$'),
    collected_at    DATE          NOT NULL,
    entry_type      TEXT          NOT NULL CHECK (entry_type IN ('visa_free', 'evisa', 'visa_required', 'citizen')),
    visa_free_days  INT           CHECK (visa_free_days > 0),
    min_savings_usd NUMERIC(12,2) CHECK (min_savings_usd >= 0),
    min_income_usd  NUMERIC(12,2) CHECK (min_income_usd >= 0),
    note            TEXT,
    source_url      TEXT          NOT NULL CHECK (char_length(btrim(source_url)) > 0),
    UNIQUE (country_id, citizenship, collected_at),
    -- безвиз без срока не имеет смысла для правила entry
    CHECK (entry_type <> 'visa_free' OR visa_free_days IS NOT NULL)
);

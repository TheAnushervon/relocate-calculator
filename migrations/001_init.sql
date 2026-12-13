-- 001: начальная схема «Релокейт-калькулятора». Деньги в USD, NUMERIC(12,2).

CREATE TABLE users (
    id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    email         TEXT        NOT NULL UNIQUE,
    password_hash TEXT        NOT NULL,
    role          TEXT        NOT NULL DEFAULT 'user' CHECK (role IN ('user', 'admin')),
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE profiles (
    id                   BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id              BIGINT        NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    name                 TEXT          NOT NULL CHECK (char_length(btrim(name)) BETWEEN 1 AND 80),
    net_income_usd       NUMERIC(12,2) NOT NULL CHECK (net_income_usd >= 0),
    savings_usd          NUMERIC(12,2) NOT NULL CHECK (savings_usd >= 0),
    monthly_expenses_usd NUMERIC(12,2) NOT NULL CHECK (monthly_expenses_usd >= 0),
    profession           TEXT,
    experience_years     INT           NOT NULL DEFAULT 0 CHECK (experience_years BETWEEN 0 AND 60),
    age                  INT           NOT NULL CHECK (age BETWEEN 16 AND 100),
    languages            TEXT,
    citizenship          TEXT          NOT NULL DEFAULT 'TJ',
    residence_status     TEXT          NOT NULL DEFAULT 'none'
                         CHECK (residence_status IN ('none', 'student', 'work_permit', 'residence_permit')),
    diploma_recognized   BOOLEAN       NOT NULL DEFAULT false,
    criminal_record      BOOLEAN       NOT NULL DEFAULT false,
    target_runway_months INT           NOT NULL DEFAULT 6 CHECK (target_runway_months BETWEEN 1 AND 36),
    archived_at          TIMESTAMPTZ,
    created_at           TIMESTAMPTZ   NOT NULL DEFAULT now()
);

CREATE TABLE countries (
    id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    code        CHAR(2)     NOT NULL UNIQUE CHECK (code ~ '^[A-Z]{2}$'),
    name        TEXT        NOT NULL UNIQUE CHECK (char_length(btrim(name)) >= 1),
    region      TEXT,
    archived_at TIMESTAMPTZ
);

CREATE TABLE country_indicators (
    id                 BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    country_id         BIGINT        NOT NULL REFERENCES countries (id),
    collected_at       DATE          NOT NULL,
    cost_living_usd    NUMERIC(12,2) NOT NULL CHECK (cost_living_usd >= 0),
    rent_1br_usd       NUMERIC(12,2) NOT NULL CHECK (rent_1br_usd >= 0),
    avg_net_salary_usd NUMERIC(12,2) NOT NULL CHECK (avg_net_salary_usd >= 0),
    tax_rate_pct       NUMERIC(5,2)  NOT NULL CHECK (tax_rate_pct BETWEEN 0 AND 60),
    entry_type         TEXT          NOT NULL CHECK (entry_type IN ('visa_free', 'evisa', 'visa_required')),
    visa_free_days     INT           CHECK (visa_free_days > 0),
    min_savings_usd    NUMERIC(12,2) CHECK (min_savings_usd >= 0),
    note               TEXT,
    source_url         TEXT          NOT NULL CHECK (char_length(btrim(source_url)) > 0),
    UNIQUE (country_id, collected_at),
    -- безвиз без указания срока не имеет смысла для правила entry
    CHECK (entry_type <> 'visa_free' OR visa_free_days IS NOT NULL)
);

CREATE TABLE assessments (
    id                  BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id             BIGINT        NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    profile_id          BIGINT        REFERENCES profiles (id) ON DELETE SET NULL,
    country_id          BIGINT        NOT NULL REFERENCES countries (id),
    indicator_id        BIGINT        NOT NULL REFERENCES country_indicators (id),
    expected_income_usd NUMERIC(12,2) NOT NULL CHECK (expected_income_usd >= 0),
    profile_snapshot    JSONB         NOT NULL,
    indicators_snapshot JSONB         NOT NULL,
    verdict             TEXT          NOT NULL CHECK (verdict IN ('ready', 'almost', 'not_ready')),
    shortfall_usd       NUMERIC(12,2) NOT NULL CHECK (shortfall_usd >= 0),
    months_to_ready     INT           CHECK (months_to_ready >= 0),
    idempotency_key     TEXT          NOT NULL CHECK (char_length(idempotency_key) BETWEEN 1 AND 100),
    archived_at         TIMESTAMPTZ,
    created_at          TIMESTAMPTZ   NOT NULL DEFAULT now(),
    UNIQUE (user_id, idempotency_key)
);

CREATE TABLE assessment_items (
    id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    assessment_id BIGINT  NOT NULL REFERENCES assessments (id) ON DELETE CASCADE,
    kind          TEXT    NOT NULL CHECK (kind IN ('budget', 'runway', 'entry', 'legal')),
    status        TEXT    NOT NULL CHECK (status IN ('pass', 'warn', 'fail')),
    value         NUMERIC,
    threshold     NUMERIC,
    note          TEXT,
    UNIQUE (assessment_id, kind)
);

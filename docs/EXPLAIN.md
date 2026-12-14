# EXPLAIN ANALYZE: история оценок до и после индекса

Файл создан скриптом `scripts/explain_history.py` (воспроизводится одной командой). Данные вымышленные.

- Оценок в таблице: **150 000** (300 пользователей: у одного 20 000, у остальных поровну), около 3% в архиве.
- Размер таблицы `assessments` вместе с индексами: 141 MB до, 147 MB после. Индекс: **5784 kB**, построен за 0.2 с.
- Среда: PostgreSQL 16 в Docker, Linux; время замера: лучшее из 7 прогонов (в скобках медиана), в миллисекундах.
- Запрос берётся из приложения (`history_sql`): `WHERE user_id = ? [AND country_id = ?] AND archived_at IS NULL ORDER BY created_at DESC, id DESC LIMIT 50`.

## Итог

| Случай | До индекса | После индекса | Сортировка после |
|---|---|---|---|
| A. вся история, обычный пользователь (около 450 оценок) | 2.92 мс (3.27) | **0.35 мс** (0.50) | нет |
| B. вся история, активный пользователь (20 000 оценок) | 47.43 мс (49.35) | **0.47 мс** (0.50) | нет |
| C. история по стране, обычный пользователь | 0.90 мс (1.13) | **0.67 мс** (0.73) | нет |
| D. история по стране, активный пользователь | 17.16 мс (18.42) | **0.69 мс** (0.76) | нет |

## Какие индексы пробовали (лучшее время, мс; тот же запрос с LIMIT)

| Вариант индекса | A: вся история, обычный | B: вся история, активный | C: страна, обычный | D: страна, активный |
|---|---|---|---|---|
| без индекса (только ключ идемпотентности) | 3.54 | 50.03 | 0.81 | 16.95 |
| 1. из ТЗ: (user_id, country_id, created_at DESC) | 3.19 | 48.81 | 0.56 | 0.67 |
| 2. (user_id, country_id, created_at DESC, id DESC), частичный | 2.89 | 48.33 | 0.38 | 0.38 |
| 3. выбранный: (user_id, created_at DESC, id DESC), частичный | 0.35 | 0.39 | 0.54 | 0.54 |

Вывод: индекс из ТЗ ускоряет только запросы по стране, а основной вид «вся история» не ускоряет (сортировка остаётся). Выбранный индекс без страны покрывает оба вида: страна фильтрует строки, уже прочитанные по индексу. Варианты 1 и 2 чуть быстрее на запросах по стране (разница доли миллисекунды), вариант 3 выбран потому, что он единственный ускоряет основной вид. Индекс нужен только вместе с `LIMIT`: при предварительном замере без `LIMIT` (приложение читало и сортировало всю историю, 20 000 строк) индекс почти не помогал (около 172 против 143 мс), этот замер в скрипт не входит. Поэтому история стала постраничной.

## Планы (лучший прогон)

### A. вся история, обычный пользователь (около 450 оценок)

До:
```text
Limit  (cost=1552.34..1552.46 rows=50 width=47) (actual time=2.741..2.856 rows=50 loops=1)
  Buffers: shared hit=452
  ->  Sort  (cost=1552.34..1553.39 rows=420 width=47) (actual time=2.738..2.782 rows=50 loops=1)
        Sort Key: a.created_at DESC, a.id DESC
        Sort Method: top-N heapsort  Memory: 32kB
        Buffers: shared hit=452
        ->  Nested Loop  (cost=15.92..1538.39 rows=420 width=47) (actual time=0.098..2.294 rows=422 loops=1)
              Buffers: shared hit=452
              ->  Bitmap Heap Scan on assessments a  (cost=15.77..1527.43 rows=420 width=44) (actual time=0.087..0.829 rows=422 loops=1)
                    Recheck Cond: (user_id = '5'::smallint)
                    Filter: (archived_at IS NULL)
                    Rows Removed by Filter: 13
                    Heap Blocks: exact=435
                    Buffers: shared hit=440
                    ->  Bitmap Index Scan on assessments_user_id_idempotency_key_key  (cost=0.00..15.67 rows=433 width=0) (actual time=0.040..0.041 rows=435 loops=1)
                          Index Cond: (user_id = '5'::smallint)
                          Buffers: shared hit=5
              ->  Memoize  (cost=0.14..0.19 rows=1 width=11) (actual time=0.001..0.001 rows=1 loops=422)
                    Cache Key: a.country_id
                    Cache Mode: logical
                    Hits: 416  Misses: 6  Evictions: 0  Overflows: 0  Memory Usage: 1kB
                    Buffers: shared hit=12
                    ->  Index Scan using countries_pkey on countries c  (cost=0.13..0.18 rows=1 width=11) (actual time=0.002..0.002 rows=1 loops=6)
                          Index Cond: (id = a.country_id)
                          Buffers: shared hit=12
Planning:
  Buffers: shared hit=4
Planning Time: 0.126 ms
Execution Time: 2.916 ms
```

После (`assessments_history_idx`):
```text
Limit  (cost=0.56..187.99 rows=50 width=47) (actual time=0.016..0.305 rows=50 loops=1)
  Buffers: shared hit=66
  ->  Nested Loop  (cost=0.56..2002.30 rows=534 width=47) (actual time=0.014..0.238 rows=50 loops=1)
        Buffers: shared hit=66
        ->  Index Scan using assessments_history_idx on assessments a  (cost=0.42..1988.74 rows=534 width=44) (actual time=0.006..0.073 rows=50 loops=1)
              Index Cond: (user_id = '5'::smallint)
              Buffers: shared hit=54
        ->  Memoize  (cost=0.14..0.18 rows=1 width=11) (actual time=0.001..0.001 rows=1 loops=50)
              Cache Key: a.country_id
              Cache Mode: logical
              Hits: 44  Misses: 6  Evictions: 0  Overflows: 0  Memory Usage: 1kB
              Buffers: shared hit=12
              ->  Index Scan using countries_pkey on countries c  (cost=0.13..0.17 rows=1 width=11) (actual time=0.001..0.001 rows=1 loops=6)
                    Index Cond: (id = a.country_id)
                    Buffers: shared hit=12
Planning:
  Buffers: shared hit=4
Planning Time: 0.158 ms
Execution Time: 0.351 ms
```

### B. вся история, активный пользователь (20 000 оценок)

До:
```text
Limit  (cost=18754.84..18760.67 rows=50 width=47) (actual time=44.216..47.336 rows=50 loops=1)
  Buffers: shared hit=16337 read=517 written=24
  ->  Gather Merge  (cost=18754.84..20645.44 rows=16204 width=47) (actual time=44.213..47.232 rows=50 loops=1)
        Workers Planned: 2
        Workers Launched: 2
        Buffers: shared hit=16337 read=517 written=24
        ->  Sort  (cost=17754.81..17775.07 rows=8102 width=47) (actual time=41.693..41.735 rows=38 loops=3)
              Sort Key: a.created_at DESC, a.id DESC
              Sort Method: top-N heapsort  Memory: 32kB
              Buffers: shared hit=16337 read=517 written=24
              Worker 0:  Sort Method: top-N heapsort  Memory: 32kB
              Worker 1:  Sort Method: top-N heapsort  Memory: 33kB
              ->  Hash Join  (cost=1.14..17485.67 rows=8102 width=47) (actual time=0.141..34.735 rows=6465 loops=3)
                    Hash Cond: (a.country_id = c.id)
                    Buffers: shared hit=16249 read=517 written=24
                    ->  Parallel Seq Scan on assessments a  (cost=0.00..17448.25 rows=8102 width=44) (actual time=0.015..22.749 rows=6465 loops=3)
                          Filter: ((archived_at IS NULL) AND (user_id = '1'::smallint))
                          Rows Removed by Filter: 43535
                          Buffers: shared hit=16150 read=517 written=24
                    ->  Hash  (cost=1.06..1.06 rows=6 width=11) (actual time=0.040..0.043 rows=6 loops=3)
                          Buckets: 1024  Batches: 1  Memory Usage: 9kB
                          Buffers: shared hit=3
                          ->  Seq Scan on countries c  (cost=0.00..1.06 rows=6 width=11) (actual time=0.016..0.023 rows=6 loops=3)
                                Buffers: shared hit=3
Planning:
  Buffers: shared hit=4
Planning Time: 0.237 ms
Execution Time: 47.431 ms
```

После (`assessments_history_idx`):
```text
Limit  (cost=0.56..122.50 rows=50 width=47) (actual time=0.024..0.401 rows=50 loops=1)
  Buffers: shared hit=65
  ->  Nested Loop  (cost=0.56..46662.83 rows=19133 width=47) (actual time=0.022..0.308 rows=50 loops=1)
        Buffers: shared hit=65
        ->  Index Scan using assessments_history_idx on assessments a  (cost=0.42..46217.64 rows=19133 width=44) (actual time=0.011..0.083 rows=50 loops=1)
              Index Cond: (user_id = '1'::smallint)
              Buffers: shared hit=53
        ->  Memoize  (cost=0.14..0.16 rows=1 width=11) (actual time=0.001..0.001 rows=1 loops=50)
              Cache Key: a.country_id
              Cache Mode: logical
              Hits: 44  Misses: 6  Evictions: 0  Overflows: 0  Memory Usage: 1kB
              Buffers: shared hit=12
              ->  Index Scan using countries_pkey on countries c  (cost=0.13..0.15 rows=1 width=11) (actual time=0.002..0.002 rows=1 loops=6)
                    Index Cond: (id = a.country_id)
                    Buffers: shared hit=12
Planning:
  Buffers: shared hit=4
Planning Time: 0.207 ms
Execution Time: 0.466 ms
```

### C. история по стране, обычный пользователь

До:
```text
Limit  (cost=1532.39..1532.51 rows=50 width=47) (actual time=0.700..0.841 rows=50 loops=1)
  Buffers: shared hit=441
  ->  Sort  (cost=1532.39..1532.57 rows=71 width=47) (actual time=0.697..0.759 rows=50 loops=1)
        Sort Key: a.created_at DESC, a.id DESC
        Sort Method: quicksort  Memory: 34kB
        Buffers: shared hit=441
        ->  Nested Loop  (cost=15.69..1530.21 rows=71 width=47) (actual time=0.105..0.623 rows=73 loops=1)
              Buffers: shared hit=441
              ->  Seq Scan on countries c  (cost=0.00..1.07 rows=1 width=11) (actual time=0.005..0.007 rows=1 loops=1)
                    Filter: (id = '3'::smallint)
                    Rows Removed by Filter: 5
                    Buffers: shared hit=1
              ->  Bitmap Heap Scan on assessments a  (cost=15.69..1528.42 rows=71 width=44) (actual time=0.095..0.491 rows=73 loops=1)
                    Recheck Cond: (user_id = '5'::smallint)
                    Filter: ((archived_at IS NULL) AND (country_id = '3'::smallint))
                    Rows Removed by Filter: 362
                    Heap Blocks: exact=435
                    Buffers: shared hit=440
                    ->  Bitmap Index Scan on assessments_user_id_idempotency_key_key  (cost=0.00..15.67 rows=433 width=0) (actual time=0.038..0.039 rows=435 loops=1)
                          Index Cond: (user_id = '5'::smallint)
                          Buffers: shared hit=5
Planning Time: 0.081 ms
Execution Time: 0.900 ms
```

После (`assessments_history_idx`):
```text
Limit  (cost=0.42..1132.14 rows=50 width=47) (actual time=0.032..0.589 rows=50 loops=1)
  Buffers: shared hit=296
  ->  Nested Loop  (cost=0.42..1992.25 rows=88 width=47) (actual time=0.030..0.497 rows=50 loops=1)
        Buffers: shared hit=296
        ->  Index Scan using assessments_history_idx on assessments a  (cost=0.42..1990.07 rows=88 width=44) (actual time=0.018..0.206 rows=50 loops=1)
              Index Cond: (user_id = '5'::smallint)
              Filter: (country_id = '3'::smallint)
              Rows Removed by Filter: 240
              Buffers: shared hit=295
        ->  Materialize  (cost=0.00..1.08 rows=1 width=11) (actual time=0.001..0.002 rows=1 loops=50)
              Buffers: shared hit=1
              ->  Seq Scan on countries c  (cost=0.00..1.07 rows=1 width=11) (actual time=0.004..0.007 rows=1 loops=1)
                    Filter: (id = '3'::smallint)
                    Rows Removed by Filter: 5
                    Buffers: shared hit=1
Planning Time: 0.097 ms
Execution Time: 0.670 ms
```

### D. история по стране, активный пользователь

До:
```text
Limit  (cost=18632.32..18632.45 rows=50 width=47) (actual time=16.951..17.055 rows=50 loops=1)
  Buffers: shared hit=2377
  ->  Sort  (cost=18632.32..18640.48 rows=3265 width=47) (actual time=16.949..16.988 rows=50 loops=1)
        Sort Key: a.created_at DESC, a.id DESC
        Sort Method: top-N heapsort  Memory: 36kB
        Buffers: shared hit=2377
        ->  Nested Loop  (cost=663.54..18523.86 rows=3265 width=47) (actual time=1.406..14.108 rows=3334 loops=1)
              Buffers: shared hit=2377
              ->  Seq Scan on countries c  (cost=0.00..1.07 rows=1 width=11) (actual time=0.004..0.007 rows=1 loops=1)
                    Filter: (id = '3'::smallint)
                    Rows Removed by Filter: 5
                    Buffers: shared hit=1
              ->  Bitmap Heap Scan on assessments a  (cost=663.54..18490.14 rows=3265 width=44) (actual time=1.397..9.254 rows=3334 loops=1)
                    Recheck Cond: (user_id = '1'::smallint)
                    Filter: ((archived_at IS NULL) AND (country_id = '3'::smallint))
                    Rows Removed by Filter: 16666
                    Heap Blocks: exact=2223
                    Buffers: shared hit=2376
                    ->  Bitmap Index Scan on assessments_user_id_idempotency_key_key  (cost=0.00..662.72 rows=20040 width=0) (actual time=1.097..1.098 rows=20000 loops=1)
                          Index Cond: (user_id = '1'::smallint)
                          Buffers: shared hit=153
Planning Time: 0.133 ms
Execution Time: 17.165 ms
```

После (`assessments_history_idx`):
```text
Limit  (cost=0.42..734.03 rows=50 width=47) (actual time=0.028..0.627 rows=50 loops=1)
  Buffers: shared hit=292
  ->  Nested Loop  (cost=0.42..46306.00 rows=3156 width=47) (actual time=0.025..0.529 rows=50 loops=1)
        Buffers: shared hit=292
        ->  Index Scan using assessments_history_idx on assessments a  (cost=0.42..46265.47 rows=3156 width=44) (actual time=0.013..0.229 rows=50 loops=1)
              Index Cond: (user_id = '1'::smallint)
              Filter: (country_id = '3'::smallint)
              Rows Removed by Filter: 237
              Buffers: shared hit=291
        ->  Materialize  (cost=0.00..1.08 rows=1 width=11) (actual time=0.001..0.002 rows=1 loops=50)
              Buffers: shared hit=1
              ->  Seq Scan on countries c  (cost=0.00..1.07 rows=1 width=11) (actual time=0.005..0.007 rows=1 loops=1)
                    Filter: (id = '3'::smallint)
                    Rows Removed by Filter: 5
                    Buffers: shared hit=1
Planning Time: 0.101 ms
Execution Time: 0.692 ms
```


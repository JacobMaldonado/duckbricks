const _SQL_COMPLETION_VERSION = "4.1.0";
const _DRAFT_STORAGE_PREFIX = "duckbricks.query.draft.";

const DUCKDB_KEYWORDS = [
    "SELECT", "FROM", "WHERE", "GROUP BY", "ORDER BY", "HAVING", "LIMIT", "OFFSET",
    "JOIN", "LEFT JOIN", "RIGHT JOIN", "INNER JOIN", "FULL OUTER JOIN", "CROSS JOIN",
    "LATERAL JOIN", "ASOF JOIN", "ANTI JOIN", "SEMI JOIN",
    "INSERT INTO", "UPDATE", "DELETE FROM",
    "CREATE TABLE", "CREATE TABLE AS", "CREATE OR REPLACE TABLE",
    "CREATE VIEW", "CREATE OR REPLACE VIEW", "DROP TABLE", "DROP VIEW",
    "CREATE SCHEMA", "DROP SCHEMA", "ALTER TABLE",
    "WITH", "AS", "UNION", "UNION ALL", "INTERSECT", "EXCEPT",
    "DISTINCT", "ALL", "TOP", "QUALIFY",
    "AND", "OR", "NOT", "IN", "NOT IN", "EXISTS", "NOT EXISTS",
    "LIKE", "ILIKE", "BETWEEN", "IS NULL", "IS NOT NULL",
    "CASE", "WHEN", "THEN", "ELSE", "END",
    "CAST", "TRY_CAST", "OVER", "PARTITION BY",
    "ROWS BETWEEN", "RANGE BETWEEN",
    "UNBOUNDED PRECEDING", "CURRENT ROW", "UNBOUNDED FOLLOWING",
    "TRUE", "FALSE", "NULL",
    "ASC", "DESC", "NULLS FIRST", "NULLS LAST",
    "ON", "USING", "RETURNING", "EXCLUDE", "REPLACE",
    "PIVOT", "UNPIVOT", "TABLESAMPLE", "UNNEST",
    "COPY", "DESCRIBE", "SHOW", "EXPLAIN", "ANALYZE",
    "BEGIN", "COMMIT", "ROLLBACK",
].map(keyword => ({ label: keyword, type: "keyword", boost: 10 }));

const COLUMN_KEYWORDS = [
    "DISTINCT", "CASE", "CAST", "TRY_CAST", "NULL", "TRUE", "FALSE",
].map(keyword => ({ label: keyword, type: "keyword", boost: 100 }));

const DUCKDB_FUNCTIONS = [
    "count", "sum", "avg", "min", "max", "first", "last", "median", "mode",
    "stddev", "stddev_pop", "variance", "var_pop", "corr",
    "approx_count_distinct", "approx_quantile", "string_agg", "array_agg", "list_agg",
    "histogram", "bool_and", "bool_or", "any_value", "quantile",
    "row_number", "rank", "dense_rank", "percent_rank", "cume_dist", "ntile", "lag",
    "lead", "first_value", "last_value", "nth_value",
    "lower", "upper", "length", "substr", "substring", "trim", "ltrim", "rtrim",
    "replace", "regexp_replace", "regexp_extract", "split_part", "string_split",
    "concat", "concat_ws", "format", "printf", "starts_with", "ends_with", "contains",
    "instr", "position", "lpad", "rpad", "repeat", "reverse", "md5", "sha256",
    "base64", "from_base64",
    "abs", "ceil", "floor", "round", "trunc", "sqrt", "cbrt", "exp", "ln", "log",
    "log2", "log10", "power", "mod", "pi", "degrees", "radians", "sin", "cos", "tan",
    "asin", "acos", "atan", "random", "sign", "greatest", "least",
    "now", "current_date", "current_timestamp", "date_part", "extract", "date_diff",
    "datediff", "date_add", "date_trunc", "epoch", "epoch_ms", "make_date",
    "make_timestamp", "strftime", "strptime", "to_timestamp", "age", "year", "month",
    "day", "hour", "minute", "second", "quarter", "week", "dayofweek", "dayofyear",
    "coalesce", "nullif", "if", "iff", "ifnull", "nvl", "try", "typeof", "len", "strval",
    "list_aggregate", "list_filter", "list_transform", "list_sort", "list_slice",
    "list_contains", "list_position", "list_distinct", "array_length", "array_slice",
    "unnest", "flatten", "json_extract", "json_extract_string", "json_valid", "json_array",
    "json_object", "json_keys", "json_type", "to_json", "current_schema",
    "current_catalog", "version", "hash", "generate_series", "range",
].map(name => ({
    label: name,
    type: "function",
    apply: name + "()",
    boost: 200,
}));


class SqlContextParser {
    static isAfterTableContext(textBefore) {
        return /\b(?:FROM|JOIN|UPDATE|INTO)\s+[\w`"$.]*$/i.test(textBefore);
    }

    static isAfterColumnContext(textBefore) {
        return /\b(?:SELECT|WHERE|AND|OR|ON|HAVING|SET|BY)\b[^;]*$/is.test(textBefore);
    }

    static activeStatement(sql, cursorPosition) {
        const position = Math.max(0, Math.min(cursorPosition, sql.length));
        const start = sql.lastIndexOf(";", position - 1) + 1;
        const nextSeparator = sql.indexOf(";", position);
        const end = nextSeparator < 0 ? sql.length : nextSeparator;
        return { sql: sql.slice(start, end), cursor: position - start };
    }

    static extractTableReferences(sql) {
        const references = [];
        const reserved =
            "FROM|JOIN|LEFT|RIGHT|INNER|FULL|OUTER|CROSS|LATERAL|ASOF|ANTI|SEMI" +
            "|WHERE|ON|AND|OR|GROUP|ORDER|HAVING|LIMIT|OFFSET|UNION|INTERSECT|EXCEPT" +
            "|SELECT|WITH|AS|BY|SET|INTO|UPDATE|INSERT|DELETE|NOT|NULL|TRUE|FALSE";
        const expression = new RegExp(
            `\\b(?:FROM|JOIN)\\s+([\\w.\`"]+)` +
            `(?:\\s+(?:AS\\s+)?(?!(${reserved})\\b)([\\w\`"]+))?`,
            "gi",
        );
        let match;
        while ((match = expression.exec(sql)) !== null) {
            const path = match[1].replace(/[\`"]+/g, "").toLowerCase();
            const alias = (match[3] || path.split(".").pop()).replace(/[\`"]+/g, "").toLowerCase();
            references.push({ path, alias });
        }
        return references;
    }

    static extractTableAliases(sql) {
        const aliases = new Map();
        for (const reference of this.extractTableReferences(sql)) {
            aliases.set(reference.alias, reference.path);
            aliases.set(reference.path.split(".").pop(), reference.path);
        }
        return aliases;
    }

    static extractDotPrefix(wordText) {
        const dot = wordText.lastIndexOf(".");
        return dot >= 0 ? wordText.slice(0, dot) : null;
    }
}


class CompletionSchemaIndex {
    constructor(payload) {
        this.tables = Array.isArray(payload?.tables) ? payload.tables : [];
        const nameCounts = new Map();
        const schemaQualifiedNameCounts = new Map();
        for (const table of this.tables) {
            const key = table.name.toLowerCase();
            nameCounts.set(key, (nameCounts.get(key) || 0) + 1);
            const schemaQualifiedKey = `${table.schema}.${table.name}`.toLowerCase();
            schemaQualifiedNameCounts.set(
                schemaQualifiedKey,
                (schemaQualifiedNameCounts.get(schemaQualifiedKey) || 0) + 1,
            );
        }
        this.tableOptions = this.tables.map((table, ordinal) => {
            const duplicateName = nameCounts.get(table.name.toLowerCase()) > 1;
            const schemaQualifiedName = `${table.schema}.${table.name}`;
            const duplicateSchemaQualifiedName =
                schemaQualifiedNameCounts.get(schemaQualifiedName.toLowerCase()) > 1;
            const tableReference = duplicateSchemaQualifiedName
                ? table.qualified_name
                : schemaQualifiedName;
            return {
                label: duplicateName ? tableReference : table.name,
                apply: tableReference,
                type: table.asset_type === "VIEW" ? "interface" : "class",
                detail: `${table.asset_type === "VIEW" ? "view" : "table"} · ${table.catalog}.${table.schema}`,
                boost: 10000 - ordinal,
            };
        });
    }

    resolve(path) {
        const normalized = path.replace(/[\`"]+/g, "").toLowerCase();
        const exact = this.tables.find(table => table.qualified_name.toLowerCase() === normalized);
        if (exact) return exact;
        const schemaMatch = this.tables.find(
            table => `${table.schema}.${table.name}`.toLowerCase() === normalized,
        );
        if (schemaMatch) return schemaMatch;
        const shortMatches = this.tables.filter(table => table.name.toLowerCase() === normalized);
        return shortMatches.length > 0 ? shortMatches[0] : null;
    }
}


class SqlCompletionSource {
    constructor(schemaPayload) {
        this._index = new CompletionSchemaIndex(schemaPayload);
    }

    complete(context) {
        const word = context.matchBefore(/[\w`"$.]+/) ?? {
            from: context.pos,
            to: context.pos,
            text: "",
        };
        const fullSql = context.state.doc.toString();
        const statement = SqlContextParser.activeStatement(fullSql, context.pos);
        const textBefore = statement.sql.slice(0, statement.cursor);
        const inTableContext = SqlContextParser.isAfterTableContext(textBefore);
        const inColumnContext = SqlContextParser.isAfterColumnContext(textBefore);
        const wordIsEmpty = word.from === word.to;
        if (wordIsEmpty && !context.explicit && !inTableContext && !inColumnContext) return null;

        const wordText = context.state.sliceDoc(word.from, context.pos);
        const dotPrefix = SqlContextParser.extractDotPrefix(wordText);
        const references = SqlContextParser.extractTableReferences(statement.sql);

        if (dotPrefix) {
            const reference = references.find(item =>
                item.alias === dotPrefix.toLowerCase() ||
                item.path.split(".").pop() === dotPrefix.toLowerCase()
            );
            if (reference) {
                const options = this._columnsFor(reference, 0, false);
                return options.length > 0 ? {
                    from: word.from + dotPrefix.length + 1,
                    options,
                    validFor: /^[\w`"$]*$/,
                } : null;
            }
        }

        if (inTableContext) {
            return {
                from: word.from,
                options: this._index.tableOptions,
                validFor: /^[\w`"$.]*$/,
            };
        }

        if (inColumnContext) {
            const qualifyColumns = references.length > 1;
            const columnOptions = references.flatMap((reference, sourceOrdinal) =>
                this._columnsFor(reference, sourceOrdinal, qualifyColumns),
            );
            return {
                from: word.from,
                options: [...columnOptions, ...DUCKDB_FUNCTIONS, ...COLUMN_KEYWORDS],
                validFor: /^[\w`"$.]*$/,
            };
        }

        if (!context.explicit) return null;
        return {
            from: word.from,
            options: [...DUCKDB_KEYWORDS, ...DUCKDB_FUNCTIONS, ...this._index.tableOptions],
            validFor: /^[\w`"$.]*$/,
        };
    }

    _columnsFor(reference, sourceOrdinal, qualifyColumns) {
        const table = this._index.resolve(reference.path);
        if (!table) return [];
        const aliased = reference.alias !== table.name.toLowerCase();
        const source = aliased ? `${reference.alias} (${table.name})` : table.name;
        return table.columns.map((column, columnIndex) => ({
            label: column.name,
            apply: qualifyColumns ? `${reference.alias}.${column.name}` : column.name,
            type: "property",
            detail: `${column.data_type || column.type || "UNKNOWN"} · ${source}`,
            info: `${table.qualified_name}${column.nullable ? " · nullable" : " · not null"}`,
            boost: 100000 - sourceOrdinal * 1000 - (column.ordinal || columnIndex + 1),
        }));
    }
}


function createCompletionLanguageData(source) {
    const autocomplete = context => source.complete(context);
    return () => [{ autocomplete }];
}


async function _waitForEditor(editorId, maxWaitMs = 5000) {
    for (let elapsed = 0; elapsed < maxWaitMs; elapsed += 100) {
        const component = window.getElement?.(editorId);
        if (component?.editor) return component;
        await new Promise(resolve => setTimeout(resolve, 100));
    }
    return null;
}

async function _fetchSchema() {
    try {
        const response = await fetch("/api/completion/schema");
        if (response.ok) return await response.json();
    } catch (error) {
        console.warn("[sql_completion] Schema fetch failed:", error);
    }
    return { tables: [] };
}

async function _configureCompletion(component, schemaPayload) {
    const source = new SqlCompletionSource(schemaPayload);
    const languageDescription = component.languages.find(language =>
        [language.name, ...(language.alias || [])].some(name => name.toLowerCase() === "sql"),
    );
    if (!languageDescription) {
        console.error("[sql_completion] SQL language support is unavailable.");
        return;
    }
    const sqlSupport = await languageDescription.load();
    const EditorState = component.editor.state.constructor;
    const languageData = EditorState.languageData;
    const sqlLanguage = sqlSupport.language || sqlSupport;
    component.editor.dispatch({
        effects: component.languageConfig.reconfigure([
            sqlLanguage,
            languageData.of(createCompletionLanguageData(source)),
        ]),
    });
    component.__duckbricksCompletionSource = source;
}

function _attachKeybindings(component, { onExecute, onSave } = {}) {
    if (component.__duckbricksKeybindingsAttached) return;
    component.__duckbricksKeybindingsAttached = true;
    component.editor.dom.addEventListener("keydown", event => {
        if (event.shiftKey && event.key === "Enter") {
            event.preventDefault();
            event.stopPropagation();
            onExecute?.();
            return;
        }
        if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "s") {
            event.preventDefault();
            event.stopPropagation();
            onSave?.();
            return;
        }
        if (event.key === "Tab") {
            const tooltip = document.querySelector(".cm-tooltip-autocomplete");
            if (!tooltip) return;
            const selected = tooltip.querySelector('[aria-selected="true"]') || tooltip.querySelector("li");
            if (selected) {
                event.preventDefault();
                event.stopPropagation();
                selected.dispatchEvent(new MouseEvent("mousedown", { bubbles: true, cancelable: true }));
            }
        }
    }, { capture: true });
}

function _draftStorageKey(tabId) {
    return _DRAFT_STORAGE_PREFIX + String(tabId);
}

function _readRecoveredDraft(tabId) {
    try {
        const serialized = localStorage.getItem(_draftStorageKey(tabId));
        return serialized ? JSON.parse(serialized) : null;
    } catch (_) {
        return null;
    }
}

function _attachDraftRecovery(component, tabId) {
    if (tabId === undefined || tabId === null) return;
    component.__duckbricksActiveDraftId = String(tabId);
    if (!component.__duckbricksDraftRecoveryAttached) {
        component.__duckbricksDraftRecoveryAttached = true;
        const EditorView = component.editor.constructor;
        const sampleEffect = component.languageConfig.reconfigure([]);
        const appendConfig = sampleEffect.constructor.appendConfig;
        component.editor.dispatch({
            effects: appendConfig.of(EditorView.updateListener.of(update => {
                if (!update.docChanged || !component.__duckbricksActiveDraftId) return;
                try {
                    localStorage.setItem(
                        _draftStorageKey(component.__duckbricksActiveDraftId),
                        JSON.stringify({ content: update.state.doc.toString(), updatedAt: Date.now() }),
                    );
                } catch (_) {
                    // PostgreSQL autosave remains available when browser storage is unavailable.
                }
            })),
        });
    }
    const recovered = _readRecoveredDraft(tabId);
    if (recovered && typeof recovered.content === "string") {
        const current = component.editor.state.doc.toString();
        if (current !== recovered.content) {
            component.editor.dispatch({
                changes: { from: 0, to: current.length, insert: recovered.content },
            });
        }
    }
}

export async function mount(editorId, { onExecute, onSave, tabId } = {}) {
    const component = await _waitForEditor(editorId);
    if (!component) {
        console.warn("[sql_completion] Editor not found for id:", editorId);
        return;
    }
    const schema = await _fetchSchema();
    await _configureCompletion(component, schema);
    _attachKeybindings(component, { onExecute, onSave });
    _attachDraftRecovery(component, tabId);
    console.debug(
        `[sql_completion] v${_SQL_COMPLETION_VERSION} mounted with ${schema.tables?.length || 0} assets`,
    );
}

export async function refreshSchema(editorId) {
    const component = window.getElement?.(editorId);
    if (!component?.editor) return;
    await _configureCompletion(component, await _fetchSchema());
}

export async function activateDraft(editorId, tabId, persistedContent) {
    const component = await _waitForEditor(editorId);
    if (!component) return;
    component.__duckbricksActiveDraftId = String(tabId);
    const recovered = _readRecoveredDraft(tabId);
    const nextContent = recovered && typeof recovered.content === "string"
        ? recovered.content
        : persistedContent;
    const current = component.editor.state.doc.toString();
    if (current !== nextContent) {
        component.editor.dispatch({
            changes: { from: 0, to: current.length, insert: nextContent },
        });
    }
}

export function markDraftPersisted(tabId, persistedContent) {
    const recovered = _readRecoveredDraft(tabId);
    if (recovered?.content === persistedContent) {
        localStorage.removeItem(_draftStorageKey(tabId));
    }
}

export function discardDraftRecovery(tabId) {
    localStorage.removeItem(_draftStorageKey(tabId));
}

export {
    CompletionSchemaIndex,
    SqlCompletionSource,
    SqlContextParser,
    createCompletionLanguageData,
};

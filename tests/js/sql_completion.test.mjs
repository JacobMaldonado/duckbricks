import assert from "node:assert/strict";
import test from "node:test";

import {
    CompletionSchemaIndex,
    SqlCompletionSource,
    SqlContextParser,
    createCompletionLanguageData,
} from "../../app/ui/static/sql_completion.js";


const SCHEMA = {
    tables: [
        {
            catalog: "duckbricks",
            schema: "finance",
            name: "bmv_emisoras",
            qualified_name: "duckbricks.finance.bmv_emisoras",
            asset_type: "BASE TABLE",
            columns: [
                { name: "symbol", data_type: "VARCHAR", nullable: false, ordinal: 1 },
                { name: "sector", data_type: "VARCHAR", nullable: true, ordinal: 2 },
            ],
        },
        {
            catalog: "duckbricks",
            schema: "finance",
            name: "prices",
            qualified_name: "duckbricks.finance.prices",
            asset_type: "BASE TABLE",
            columns: [
                { name: "symbol", data_type: "VARCHAR", nullable: false, ordinal: 1 },
                { name: "close", data_type: "DECIMAL(18,4)", nullable: true, ordinal: 2 },
            ],
        },
    ],
};


function completionContext(markedSql, explicit = true) {
    const cursor = markedSql.indexOf("|");
    assert.notEqual(cursor, -1, "the SQL fixture must contain a cursor marker");
    const sql = markedSql.slice(0, cursor) + markedSql.slice(cursor + 1);
    return {
        pos: cursor,
        explicit,
        state: {
            doc: { toString: () => sql },
            sliceDoc: (from, to) => sql.slice(from, to),
        },
        matchBefore(expression) {
            const before = sql.slice(0, cursor);
            const anchored = new RegExp(`${expression.source}$`, expression.flags);
            const match = before.match(anchored);
            if (!match) return null;
            return { from: cursor - match[0].length, to: cursor, text: match[0] };
        },
    };
}


test("columns from the SELECT source appear before generic SQL suggestions", () => {
    const result = new SqlCompletionSource(SCHEMA).complete(
        completionContext("SELECT | FROM bmv_emisoras"),
    );

    assert.ok(result);
    assert.deepEqual(result.options.slice(0, 2).map(option => option.label), ["symbol", "sector"]);
    assert.equal(result.options[0].apply, "symbol");
    assert.equal(result.options[0].detail, "VARCHAR · bmv_emisoras");
    assert.match(result.options[0].info, /duckbricks\.finance\.bmv_emisoras/);
    assert.ok(result.options[0].boost > result.options[2].boost);
});


test("joined table columns identify and insert their source alias", () => {
    const result = new SqlCompletionSource(SCHEMA).complete(
        completionContext(
            "SELECT | FROM bmv_emisoras AS e JOIN prices p ON e.symbol = p.symbol",
        ),
    );

    assert.ok(result);
    const sourceColumns = result.options.slice(0, 4);
    assert.deepEqual(sourceColumns.map(option => option.apply), [
        "e.symbol",
        "e.sector",
        "p.symbol",
        "p.close",
    ]);
    assert.equal(sourceColumns[0].detail, "VARCHAR · e (bmv_emisoras)");
    assert.equal(sourceColumns[3].detail, "DECIMAL(18,4) · p (prices)");
});


test("alias-dot completion only returns columns for that source", () => {
    const result = new SqlCompletionSource(SCHEMA).complete(
        completionContext(
            "SELECT p.| FROM bmv_emisoras AS e JOIN prices p ON e.symbol = p.symbol",
        ),
    );

    assert.ok(result);
    assert.deepEqual(result.options.map(option => option.label), ["symbol", "close"]);
    assert.deepEqual(result.options.map(option => option.apply), ["symbol", "close"]);
});


test("FROM context only offers canonical table choices", () => {
    const result = new SqlCompletionSource(SCHEMA).complete(completionContext("SELECT * FROM |"));

    assert.ok(result);
    assert.deepEqual(result.options.map(option => option.label), ["bmv_emisoras", "prices"]);
    assert.deepEqual(result.options.map(option => option.apply), [
        "finance.bmv_emisoras",
        "finance.prices",
    ]);
    assert.ok(result.options.every(option => ["class", "interface"].includes(option.type)));
});


test("completion uses only the statement containing the cursor", () => {
    const result = new SqlCompletionSource(SCHEMA).complete(
        completionContext("SELECT * FROM prices; SELECT | FROM bmv_emisoras"),
    );

    assert.ok(result);
    const columns = result.options.filter(option => option.type === "property");
    assert.deepEqual(columns.map(option => option.label), ["symbol", "sector"]);
});


test("duplicate short table names are displayed and inserted with their schemas", () => {
    const index = new CompletionSchemaIndex({
        tables: [
            SCHEMA.tables[1],
            {
                ...SCHEMA.tables[1],
                schema: "analytics",
                qualified_name: "duckbricks.analytics.prices",
            },
        ],
    });

    assert.deepEqual(index.tableOptions.map(option => option.label), [
        "finance.prices",
        "analytics.prices",
    ]);
    assert.deepEqual(index.tableOptions.map(option => option.apply), [
        "finance.prices",
        "analytics.prices",
    ]);
});


test("matching schema and table names across catalogs retain catalog qualification", () => {
    const index = new CompletionSchemaIndex({
        tables: [
            SCHEMA.tables[1],
            {
                ...SCHEMA.tables[1],
                catalog: "warehouse",
                qualified_name: "warehouse.finance.prices",
            },
        ],
    });

    assert.deepEqual(index.tableOptions.map(option => option.apply), [
        "duckbricks.finance.prices",
        "warehouse.finance.prices",
    ]);
});


test("parser preserves aliases and isolates active statements", () => {
    assert.deepEqual(
        SqlContextParser.extractTableReferences(
            "SELECT * FROM orders o JOIN customers AS c ON o.customer_id = c.id",
        ),
        [
            { path: "orders", alias: "o" },
            { path: "customers", alias: "c" },
        ],
    );
    const sql = "SELECT * FROM prices; SELECT  FROM bmv_emisoras; SELECT 1";
    const cursor = sql.indexOf(" FROM bmv_emisoras");
    assert.deepEqual(SqlContextParser.activeStatement(sql, cursor), {
        sql: " SELECT  FROM bmv_emisoras",
        cursor: " SELECT ".length,
    });
});


test("CodeMirror receives a stable completion function identity", () => {
    const calls = [];
    const source = {
        complete(context) {
            calls.push(context);
            return { from: context.pos, options: [{ label: "symbol" }] };
        },
    };
    const languageData = createCompletionLanguageData(source);

    const firstRead = languageData()[0].autocomplete;
    const secondRead = languageData()[0].autocomplete;
    assert.equal(firstRead, secondRead);
    assert.deepEqual(firstRead({ pos: 3 }), {
        from: 3,
        options: [{ label: "symbol" }],
    });
    assert.equal(calls.length, 1);
});

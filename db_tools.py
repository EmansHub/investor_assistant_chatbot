from langchain.tools import tool
from config import get_connection, llm

# ---------- Database helpers (paging long results) ----------
PAGE_SIZE = 10
_last = {"query": "", "pos": 0}   # the long list being browsed: its query and how far it was shown (no rows stored)

def _is_id_col(col: str) -> bool:
    c = col.lower()
    return c == "id" or c.endswith("_id")

def _prepare(rows, cols):
    """Hide ID columns and turn values into plain text."""
    keep = [i for i, c in enumerate(cols) if not _is_id_col(c)]
    return [tuple(str(r[i]) for i in keep) for r in rows], [cols[i] for i in keep]

def _run(query: str):
    connection = get_connection()   # applies the investor/RLS setting
    try:
        cursor = connection.cursor()
        cursor.execute(query)
        return cursor.fetchall(), [d[0] for d in cursor.description]
    finally:
        connection.close()

def _show(start: int) -> str:
    """One page of the saved query, with a note on how much is left."""
    rows, cols = _run(_last["query"])
    page = rows[start:start + PAGE_SIZE]
    if not page:
        return "[no more rows]"
    end = start + len(page)
    _last["pos"] = end
    left = len(rows) - end
    tail = f"{left} more available" if left else "end of list"
    page, cols = _prepare(page, cols)
    return f"columns: {cols}\n{page}\n[showing {start + 1}-{end} of {len(rows)}; {tail}]"


# ---------- Database tools ----------
@tool
def sql_db_list_tables() -> str:
    """Input is an empty string, output is a comma-separated list of tables in the database."""
    connection = get_connection()
    try:
        cursor = connection.cursor()
        cursor.execute("""
            SELECT table_name FROM information_schema.tables
            WHERE table_schema = 'public' AND table_type = 'BASE TABLE';
        """)
        tables = [row[0] for row in cursor.fetchall()]
        return ", ".join(tables)
    finally:
        connection.close()


@tool
def sql_db_schema(table_names: str) -> str:
    """Input to this tool is a comma-separated list of tables, output is the schema and sample rows for those tables.
    Be sure that the tables actually exist by calling sql_db_list_tables first!
    Example Input: table1, table2, table3"""
    connection = get_connection()
    try:
        cursor = connection.cursor()
        cursor.execute("""
            SELECT table_name FROM information_schema.tables
            WHERE table_schema = 'public' AND table_type = 'BASE TABLE';
        """)
        valid_tables = {row[0] for row in cursor.fetchall()}
        results = []
        for table in table_names.split(","):
            table = table.strip()
            if table not in valid_tables:
                results.append(f"Error: table_names {{{table!r}}} not found in database")
                continue
            cursor.execute("""
                SELECT column_name, data_type, is_nullable
                FROM information_schema.columns
                WHERE table_schema = 'public' AND table_name = %s
                ORDER BY ordinal_position;
            """, (table,))
            columns = cursor.fetchall()
            if columns:
                col_defs = ",\n".join(
                    f'    "{name}" {dtype}' + ("" if nullable == "YES" else " NOT NULL")
                    for name, dtype, nullable in columns
                )
                results.append(f'CREATE TABLE "{table}" (\n{col_defs}\n)')
                try:
                    quoted_table = '"' + table.replace('"', '""') + '"'
                    cursor.execute(f"SELECT * FROM {quoted_table} LIMIT 3;")
                    rows = cursor.fetchall()
                    if rows:
                        col_names = [description[0] for description in cursor.description]
                        results.append(
                            f"/*\n3 rows from {table} table:\n"
                            + "\t".join(col_names)
                            + "\n"
                            + "\n".join("\t".join(str(x) for x in row) for row in rows)
                            + "\n*/"
                        )
                except Exception as e:
                    connection.rollback()
                    results.append(f"Error fetching sample rows: {e}")
        return "\n\n".join(results)
    finally:
        connection.close()

@tool
def sql_db_query(query: str) -> str:
    """Input to this tool is a detailed and correct SQL query, output is a result from the database.
    If the query is not correct, an error message will be returned.
    If an error is returned, rewrite the query, check the query, and try again.
    If you encounter an issue with 'column "xxxx" does not exist', use sql_db_schema to query the correct table fields."""
    connection = get_connection()

    try:
        cursor = connection.cursor()
        cursor.execute(query)
        res = cursor.fetchall()
        return str(res)
    except Exception as e:
        return f"Error: {e}"
    finally:
        connection.close()

@tool
def sql_db_query_paged(query: str) -> str:
    """Input to this tool is a detailed and correct SQL query, output is a result from the database.
    Long results come back one page at a time, ending with a note on how many rows remain.
    If the query is not correct, an error message will be returned.
    If an error is returned, rewrite the query, check the query, and try again.
    If you encounter an issue with 'column "xxxx" does not exist', use sql_db_schema to query the correct table fields."""
    try:
        rows, cols = _run(query)
        if len(rows) <= PAGE_SIZE:            # short result: return all of it
            _last.update(query="", pos=0)
            rows, cols = _prepare(rows, cols)
            return f"columns: {cols}\n{rows}"
        if "order by" not in query.lower():   # pages are made by re-running, so the order must be fixed
            return "Error: this is a long list. Add an ORDER BY to the query so the order stays the same between pages, then run it again."
        _last.update(query=query, pos=0)      # remember the query, not the rows
        return _show(0)
    except Exception as e:
        return f"Error: {e}"

@tool
def sql_db_next_page() -> str:
    """Returns the next rows of the most recent long query result. Use only when the user asks for more of the list they were just shown. Takes no input."""
    if not _last["query"]:
        return "[no list to continue]"
    return _show(_last["pos"])


@tool
def sql_db_query_checker(query: str) -> str:
    """Use this tool to double check if your query is correct before executing it.
    Always use this tool before executing a query with sql_db_query!"""
    trigger_prompt = """{query}
Double check the PostgreSQL query above for common mistakes, including:
- Using NOT IN with NULL values
- Using UNION when UNION ALL should have been used
- Using BETWEEN for exclusive ranges
- Data type mismatch in predicates
- Properly quoting identifiers (mixed-case names need double quotes)
- Using the correct number of arguments for functions
- Casting to the correct data type
- Using the proper columns for joins
- Columns in SELECT missing from GROUP BY
- Case-sensitive string comparisons (consider ILIKE)

If there are any of the above mistakes, rewrite the query. If there are no mistakes, just reproduce the original query.

Output the final SQL query only.

SQL Query: """.format(query=query)

    response = llm.invoke(trigger_prompt)
    return response.content.strip()

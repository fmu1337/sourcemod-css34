/**
 * css34_db_probe: real queries through dbi.sqlite, dbi.pgsql and dbi.mysql
 * (db-query-test.sh). The script runs these server commands over RCON and reads
 * one result line per label from the SourceMod log; the plugin does nothing
 * until they run. Kept out of the top level of testing/plugins, so the botplay suites do not
 * load it.
 *
 *   css34_db_probe <label> <databases.cfg entry>
 *       SQL_Connect, then on the main thread: DROP / CREATE a table, INSERT a
 *       row with a quote and UTF-8 in it (Escape), SELECT it back, UPDATE it,
 *       DROP the table; affected and row counts are checked.
 *   css34_db_probe_async <label> <databases.cfg entry>
 *       Database.Connect (worker thread), then the same round trip as one
 *       Transaction on the driver's thread.
 *
 * Result: "[css34_db_probe] <label> ok driver=<ident> id=42 name=match" or
 * "[css34_db_probe] <label> FAIL <what>: <error>".
 */
#include <sourcemod>

#pragma semicolon 1
#pragma newdecls required

public Plugin myinfo =
{
	name = "css34_db_probe",
	author = "css34",
	description = "sqlite / pgsql / mysql query round trip (db-query-test.sh)",
	version = "1.0",
	url = "https://github.com/fmu1337/sourcemod-css34"
};

// A quote (Escape) and two-byte UTF-8 (u-umlaut) must come back unchanged.
#define PROBE_NAME "it's css34 ü"

ArrayList g_Labels;
ArrayList g_Keep;

public void OnPluginStart()
{
	g_Labels = new ArrayList(ByteCountToCells(64));
	g_Keep = new ArrayList();
	RegServerCmd("css34_db_probe", Command_Probe, "<label> <databases.cfg entry>: query round trip on the main thread");
	RegServerCmd("css34_db_probe_async", Command_ProbeAsync,
		"<label> <databases.cfg entry>: threaded connect + transaction round trip");
}

public void OnPluginEnd()
{
	for (int i = 0; i < g_Keep.Length; i++)
	{
		Handle h = g_Keep.Get(i);
		delete h;
	}
}

static void Report(const char[] label, const char[] format, any ...)
{
	char buffer[768];
	VFormat(buffer, sizeof(buffer), format, 3);
	LogMessage("[css34_db_probe] %s %s", label, buffer);
	PrintToServer("[css34_db_probe] %s %s", label, buffer);
}

// One table per label: the async round trip runs beside the next command.
static void Queries(Database db, const char[] label, char[] drop, char[] create, char[] insert,
	char[] select, char[] update, int size)
{
	char escaped[64];
	db.Escape(PROBE_NAME, escaped, sizeof(escaped));
	Format(drop, size, "DROP TABLE IF EXISTS css34_probe_%s", label);
	Format(create, size, "CREATE TABLE css34_probe_%s (id INTEGER NOT NULL, name VARCHAR(64) NOT NULL)", label);
	Format(insert, size, "INSERT INTO css34_probe_%s (id, name) VALUES (42, '%s')", label, escaped);
	Format(select, size, "SELECT id, name FROM css34_probe_%s WHERE id = 42", label);
	Format(update, size, "UPDATE css34_probe_%s SET id = 43 WHERE id = 42", label);
}

static bool Exec(Database db, const char[] label, const char[] query, int affected = -1)
{
	if (!SQL_FastQuery(db, query))
	{
		char error[256];
		SQL_GetError(db, error, sizeof(error));
		Report(label, "FAIL query \"%s\": %s", query, error);
		return false;
	}
	if (affected >= 0 && SQL_GetAffectedRows(db) != affected)
	{
		Report(label, "FAIL \"%s\" affected %d rows (expected %d)", query, SQL_GetAffectedRows(db), affected);
		return false;
	}
	return true;
}

// Reports the row and returns whether it is the one inserted.
static bool CheckRow(const char[] label, const char[] ident, DBResultSet rs)
{
	if (rs.RowCount != 1 || !rs.FetchRow())
	{
		Report(label, "FAIL select returned %d rows (expected 1)", rs.RowCount);
		return false;
	}
	char name[64];
	int id = rs.FetchInt(0);
	rs.FetchString(1, name, sizeof(name));
	if (id != 42 || !StrEqual(name, PROBE_NAME))
	{
		Report(label, "FAIL select returned id=%d name=\"%s\"", id, name);
		return false;
	}
	Report(label, "ok driver=%s id=%d name=match", ident, id);
	return true;
}

public Action Command_Probe(int args)
{
	char label[64], conf[64], error[256], ident[16];
	if (args != 2)
	{
		Report("-", "FAIL usage: css34_db_probe <label> <databases.cfg entry>");
		return Plugin_Handled;
	}
	GetCmdArg(1, label, sizeof(label));
	GetCmdArg(2, conf, sizeof(conf));

	Database db = SQL_Connect(conf, false, error, sizeof(error));
	if (db == null)
	{
		Report(label, "FAIL connect %s: %s", conf, error);
		return Plugin_Handled;
	}
	db.Driver.GetIdentifier(ident, sizeof(ident));

	char drop[192], create[192], insert[192], select[192], update[192];
	Queries(db, label, drop, create, insert, select, update, sizeof(drop));
	if (Exec(db, label, drop) && Exec(db, label, create) && Exec(db, label, insert, 1))
	{
		DBResultSet rs = SQL_Query(db, select);
		if (rs == null)
		{
			SQL_GetError(db, error, sizeof(error));
			Report(label, "FAIL query \"%s\": %s", select, error);
		}
		else
		{
			// Report "ok" only once the UPDATE and DROP went through too.
			char name[64];
			int rows = rs.RowCount, id = -1;
			if (rs.FetchRow())
			{
				id = rs.FetchInt(0);
				rs.FetchString(1, name, sizeof(name));
			}
			delete rs;
			if (rows != 1 || id != 42 || !StrEqual(name, PROBE_NAME))
				Report(label, "FAIL select returned %d rows, id=%d name=\"%s\"", rows, id, name);
			else if (Exec(db, label, update, 1) && Exec(db, label, drop))
				Report(label, "ok driver=%s id=%d name=match", ident, id);
		}
	}
	delete db;
	return Plugin_Handled;
}

public Action Command_ProbeAsync(int args)
{
	char label[64], conf[64];
	if (args != 2)
	{
		Report("-", "FAIL usage: css34_db_probe_async <label> <databases.cfg entry>");
		return Plugin_Handled;
	}
	GetCmdArg(1, label, sizeof(label));
	GetCmdArg(2, conf, sizeof(conf));
	int index = g_Labels.PushString(label);
	Database.Connect(OnAsyncConnected, conf, index);
	return Plugin_Handled;
}

public void OnAsyncConnected(Database db, const char[] error, any index)
{
	char label[64];
	g_Labels.GetString(index, label, sizeof(label));
	if (db == null)
	{
		Report(label, "FAIL connect (threaded): %s", error);
		return;
	}
	g_Keep.Push(db);

	char drop[192], create[192], insert[192], select[192], update[192];
	Queries(db, label, drop, create, insert, select, update, sizeof(drop));
	Transaction txn = new Transaction();
	txn.AddQuery(drop);
	txn.AddQuery(create);
	txn.AddQuery(insert);
	txn.AddQuery(select);
	txn.AddQuery(update);
	txn.AddQuery(drop);
	db.Execute(txn, OnTxnSuccess, OnTxnFailure, index);
}

public void OnTxnSuccess(Database db, any index, int numQueries, DBResultSet[] results, any[] queryData)
{
	char label[64], ident[16];
	g_Labels.GetString(index, label, sizeof(label));
	db.Driver.GetIdentifier(ident, sizeof(ident));
	if (numQueries != 6)
	{
		Report(label, "FAIL transaction ran %d queries (expected 6)", numQueries);
		return;
	}
	if (results[2].AffectedRows != 1 || results[4].AffectedRows != 1)
	{
		Report(label, "FAIL transaction: insert affected %d, update %d (expected 1 and 1)",
			results[2].AffectedRows, results[4].AffectedRows);
		return;
	}
	CheckRow(label, ident, results[3]);
}

public void OnTxnFailure(Database db, any index, int numQueries, const char[] error, int failIndex, any[] queryData)
{
	char label[64];
	g_Labels.GetString(index, label, sizeof(label));
	Report(label, "FAIL transaction query %d of %d: %s", failIndex, numQueries, error);
}

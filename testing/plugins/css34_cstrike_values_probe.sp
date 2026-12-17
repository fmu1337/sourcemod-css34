/**
 * css34 cstrike values probe.
 *
 * Reads values that depend on v34 gamedata offsets and signatures and logs
 * them next to values that come from another source, so a wrong offset shows
 * up as a mismatch instead of a silent wrong number:
 *   teamscore  CS_GetTeamScore (CheckWinLimit + CTTeamScoreOffset/TTeamScoreOffset)
 *              vs GetTeamScore (CTeam::m_iScore), after round_end
 *   attachment LookupEntityAttachment (LookupAttachment signature) on a live bot
 *   price      CS_GetWeaponPrice(.., allowDefault=true) (GetWeaponInfo +
 *              WeaponPrice) vs the v34 default prices
 *
 * Each check runs from its own timer, so a native error in one of them does
 * not hide the others. Lines:
 *   [css34_values_probe] check=teamscore cs_t=N cs_ct=N sdk_t=N sdk_ct=N match=0|1
 *   [css34_values_probe] check=attachment forward=N eyes=N primary=N found=0|1
 *   [css34_values_probe] check=price ak47=N m4a1=N awp=N deagle=N match=0|1
 */
#include <sourcemod>
#include <sdktools>
#include <cstrike>

#pragma semicolon 1
#pragma newdecls required

public Plugin myinfo =
{
	name = "css34 cstrike values probe",
	author = "sourcemod-css34",
	description = "Checks offset-based cstrike/sdktools values against independent sources",
	version = "1.0.0",
	url = "https://github.com/fmu1337/sourcemod-css34"
};

public void OnPluginStart()
{
	HookEvent("round_end", Event_RoundEnd, EventHookMode_PostNoCopy);
	HookEvent("round_freeze_end", Event_FreezeEnd, EventHookMode_PostNoCopy);
}

public void Event_RoundEnd(Event event, const char[] name, bool dontBroadcast)
{
	CreateTimer(1.0, Timer_TeamScore, _, TIMER_FLAG_NO_MAPCHANGE);
}

public void Event_FreezeEnd(Event event, const char[] name, bool dontBroadcast)
{
	CreateTimer(2.0, Timer_Attachment, _, TIMER_FLAG_NO_MAPCHANGE);
	CreateTimer(3.0, Timer_Price, _, TIMER_FLAG_NO_MAPCHANGE);
}

int FindLiveBot()
{
	for (int i = 1; i <= MaxClients; i++)
	{
		if (IsClientInGame(i) && IsFakeClient(i) && IsPlayerAlive(i))
		{
			return i;
		}
	}
	return 0;
}

public Action Timer_TeamScore(Handle timer)
{
	int sdkT = GetTeamScore(CS_TEAM_T);
	int sdkCT = GetTeamScore(CS_TEAM_CT);
	LogMessage("[css34_values_probe] check=teamscore_sdk sdk_t=%d sdk_ct=%d", sdkT, sdkCT);
	int csT = CS_GetTeamScore(CS_TEAM_T);
	int csCT = CS_GetTeamScore(CS_TEAM_CT);
	LogMessage("[css34_values_probe] check=teamscore cs_t=%d cs_ct=%d sdk_t=%d sdk_ct=%d match=%d",
		csT, csCT, sdkT, sdkCT, (csT == sdkT && csCT == sdkCT) ? 1 : 0);
	return Plugin_Stop;
}

public Action Timer_Attachment(Handle timer)
{
	int bot = FindLiveBot();
	if (bot == 0)
	{
		return Plugin_Stop;
	}
	int fwd = LookupEntityAttachment(bot, "forward");
	int eyes = LookupEntityAttachment(bot, "eyes");
	int primary = LookupEntityAttachment(bot, "primary");
	LogMessage("[css34_values_probe] check=attachment forward=%d eyes=%d primary=%d found=%d",
		fwd, eyes, primary, (fwd > 0 || eyes > 0 || primary > 0) ? 1 : 0);
	return Plugin_Stop;
}

public Action Timer_Price(Handle timer)
{
	int bot = FindLiveBot();
	if (bot == 0)
	{
		return Plugin_Stop;
	}
	int ak47 = CS_GetWeaponPrice(bot, CSWeapon_AK47, true);
	int m4a1 = CS_GetWeaponPrice(bot, CSWeapon_M4A1, true);
	int awp = CS_GetWeaponPrice(bot, CSWeapon_AWP, true);
	int deagle = CS_GetWeaponPrice(bot, CSWeapon_DEAGLE, true);
	LogMessage("[css34_values_probe] check=price ak47=%d m4a1=%d awp=%d deagle=%d match=%d",
		ak47, m4a1, awp, deagle,
		(ak47 == 2500 && m4a1 == 3100 && awp == 4750 && deagle == 650) ? 1 : 0);
	return Plugin_Stop;
}

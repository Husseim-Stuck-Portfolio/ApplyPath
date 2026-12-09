-- Hirondesk.app: compiled by install.sh with `osacompile -s` (a stay-open applet), next to run.sh.
-- It starts Hirondesk without a Terminal window, keeps the swallow in the Dock while Hirondesk runs,
-- and stops Hirondesk when you quit it from the Dock. The Quit button in Hirondesk works too:
-- the app then leaves the Dock by itself. Messages go to .application-autopilot/hirondesk.log.

property dashboardPid : missing value

on projectRoot()
	-- the folder that holds Hirondesk.app and run.sh
	return do shell script "dirname " & quoted form of (POSIX path of (path to me))
end projectRoot

on run
	set root to projectRoot()
	-- run.sh starts the dashboard and opens it in the browser, or reopens the page if Hirondesk already runs
	set dashboardPid to do shell script "cd " & quoted form of root & " && mkdir -p .application-autopilot && (./run.sh >> .application-autopilot/hirondesk.log 2>&1 & echo $!)"
end run

on reopen
	-- double-clicked again while running: bring the page back
	do shell script "cd " & quoted form of projectRoot() & " && (./run.sh >> .application-autopilot/hirondesk.log 2>&1 &)"
end reopen

on idle
	-- leave the Dock once Hirondesk has stopped (Quit button, update, or it was already running elsewhere)
	if dashboardPid is not missing value then
		try
			do shell script "kill -0 " & dashboardPid
		on error
			quit
		end try
	end if
	return 5
end idle

on quit
	if dashboardPid is not missing value then
		try
			do shell script "kill " & dashboardPid
		end try
	end if
	continue quit
end quit

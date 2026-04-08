.headers off
.mode list
SELECT id || '|' || name || '|' || kind || '|' || url FROM sources WHERE name IN ('Reuters','Spotnik','WSJ');

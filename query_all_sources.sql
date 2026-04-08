.headers off
.mode list
SELECT id || '|' || name || '|' || kind || '|' || substr(url,1,90) FROM sources ORDER BY id;

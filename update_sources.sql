UPDATE sources SET url='https://news.google.com/rss/search?q=site:reuters.com+world&hl=en-US&gl=US&ceid=US:en', kind='rss' WHERE name='Reuters';
UPDATE sources SET url='https://news.google.com/rss/search?q=site:sputnikglobe.com&hl=en-US&gl=US&ceid=US:en', kind='rss' WHERE name='Spotnik';
UPDATE sources SET url='https://feeds.a.dj.com/rss/RSSWorldNews.xml', kind='rss' WHERE name='WSJ';
SELECT id,name,kind,url FROM sources WHERE name IN ('Reuters','Spotnik','WSJ');

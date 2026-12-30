CREATE TABLE items (id int PRIMARY KEY, name text);
INSERT INTO items VALUES (1, 'invented');
GRANT SELECT, INSERT, DELETE ON items TO demo_app;

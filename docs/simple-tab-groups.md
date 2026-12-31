# Coming from Simple Tab Groups

`migrate_stg.py` turns the groups of Simple Tab Groups (STG) into Firefox's own. It rewrites the session file, so
**Firefox must be closed**. You also need a backup made by STG, for the names and colours.

1. Install Desktop Bridge, switch STG off in `about:addons` and close Firefox by its window. Ended by a signal,
   Firefox does not write the session file.
2. Rehearse. This only counts, and changes nothing:

   ```bash
   ./migrate_stg.py --session <profile>/sessionstore.jsonlz4 --stg <backup.json>
   ```

3. Run it again with `--apply`. It keeps the original beside the file and checks that every tab is there.
4. Open Firefox, and turn on "One group at a time" in the options if you want it.

Tabs that STG hid but had lost from its groups go to one more group, "Sem grupo" (no group).
`--drop-orphan-copies` leaves out those whose address is already in a real group.

**To undo:** close Firefox, run `./migrate_stg.py --restore <copy> --session <profile>/sessionstore.jsonlz4` and
switch STG on again.

Do not keep both on: STG hides tabs, and changes group by itself when you go to one of them.

*** Begin Patch
*** Update File: app/workers/position_monitor_worker.py
@@
         authorized = session.execute(
             select(TraderWatchlist.id)
@@
             .where(
                 TraderWatchlist.slot_number.is_not(None)
             )
+            .with_for_update()
         ).first()
*** End Patch
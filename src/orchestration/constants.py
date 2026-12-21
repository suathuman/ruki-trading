"""Tasinan metotlarin kullandigi modul sabitleri (src.orchestrator'dan re-export edilir)."""

# Basarisiz sure cikisini ayni ticker icin en sik bu aralikta yeniden dene.
_TIME_EXIT_RETRY_SECONDS = 900.0
# Suren bir sure-cikisi hatasi icin kritik alarmin yeniden hatirlatilma araligi.
_TIME_EXIT_REALERT_SECONDS = 6 * 3600.0

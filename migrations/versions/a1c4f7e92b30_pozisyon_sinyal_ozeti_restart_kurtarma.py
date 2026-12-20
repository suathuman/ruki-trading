"""pozisyon sinyal ozeti — yeniden baslatma kurtarmasi

Pozisyonlar yalnizca surec belleginde yasiyordu. Her yeniden baslatmada
sistem pozisyonlarini unutuyor, mutabakat brokerdeki pozisyonu "ghost"
sayiyor ve sistem kendini duraklatip bir insan bekliyordu.

Broker "hangi pozisyon acik"i bilir, "neden acildi"yi bilmez. Bu sutun
sinyalin yeniden kurulabilir ozetini tutar; boylece surec yeniden
baslayinca pozisyon hem SAHIPLENILIR hem de YONETILEBILIR kalir
(sure bazli cikis, takip stopu, ex-ante gerekce).

Revision ID: a1c4f7e92b30
Revises: 26d99e16670e
Create Date: 2026-09-10 12:05:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

import src.db.models  # ozel tipler: UTCDateTime, JSONBCompat


# revision identifiers, used by Alembic.
revision: str = 'a1c4f7e92b30'
down_revision: Union[str, None] = '26d99e16670e'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # server_default='{}': mevcut satirlar icin NULL kalmasin. Tablo su
    # an bos ama sutunun anlami "her zaman bir sozluk" olmali; None ile
    # {} ayrimini cagiranlarin her yerde ele almasi gereksiz yuktur.
    op.add_column(
        'positions',
        sa.Column(
            'signal_snapshot',
            src.db.models.JSONBCompat(),
            nullable=False,
            server_default='{}',
        ),
    )


def downgrade() -> None:
    op.drop_column('positions', 'signal_snapshot')

import logging

from sqlalchemy import Select, or_

from database.current import BanMessages, Bans
from database.transactions.DatabaseController import DatabaseTransactions
from resources.bans.ban_status import CONCEALED


class BanMessageTransactions(DatabaseTransactions):
    def get_by_ban_id(self, ban_id: int) -> str:
        with self.createsession() as session:
            return session.scalars(Select(BanMessages).where(BanMessages.ban_id == ban_id)).all()

    # ============================================================
    def add_ban_message(self, ban_id: int, guild_id: int, message_id: int) -> None:
        with self.createsession() as session:\
            # Prevent duplicate entries
            existing = session.scalar(
                Select(BanMessages).where(
                    BanMessages.message_id == message_id
                )
            )
            if existing is not None:
                return

            ban_message = BanMessages(
                ban_id=ban_id,
                server_id=guild_id,
                message_id=message_id
            )
            session.add(ban_message)
            self.commit(session)

    # ============================================================
    def delete_bm(self, message_id: int) -> None:
        with self.createsession() as session:
            bm = session.scalar(
                Select(BanMessages).where(BanMessages.message_id == message_id)
            )
            if bm:
                session.delete(bm)
                self.commit(session)
                logging.debug(f"Deleted ban message record for message {message_id}")

    # ============================================================
    def hidden_ban_copies(self) -> dict[int, list[tuple[int, int]]]:
        """The delivered copies of every hidden ban that are still on record, as
        {ban_id: [(server_id, message_id), ...]}, ordered by ban id.

        BanWatch's own copy in the staff approved channel (bans.message) is left out: it is recorded under
        the origin or support server's id but is not in a recipient's mod channel."""
        with self.createsession() as session:
            rows = session.execute(
                Select(BanMessages.ban_id, BanMessages.server_id, BanMessages.message_id)
                .join(Bans, Bans.ban_id == BanMessages.ban_id)
                .where(Bans.status.in_(CONCEALED))
                .where(or_(Bans.message.is_(None), BanMessages.message_id != Bans.message))
                .order_by(BanMessages.ban_id, BanMessages.id)
            ).all()
        copies: dict[int, list[tuple[int, int]]] = {}
        for ban_id, server_id, message_id in rows:
            copies.setdefault(ban_id, []).append((server_id, message_id))
        return copies

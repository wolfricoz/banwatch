import random

from database.factories.serverfactory import ServerFactory
from database.transactions.BanTransactions import BanTransactions
from resources.bans.ban_status import APPROVED


class BanFactory :
	def create(self, amount = 1, guild = None, status = APPROVED, reason = "reason"):
		records = []
		if not guild:
			guild = ServerFactory().create()
		if amount == 1:
			return BanTransactions().add(random.randrange(10 ** 17, 10 ** 18), guild.id, reason, "staff", status=status, approved_by="factory")
		while len(records) < amount:
			records.append(BanTransactions().add(random.randrange(10 ** 17, 10 ** 18), guild.id, reason, "staff", status=status, approved_by="factory"))
		return records
